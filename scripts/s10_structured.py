"""S10-结构化：对 MinerU/全表重读都搞砸的"多行挤一行"表，让 VLM 返回 JSON 行，
本地校验（行数/编码唯一/单值单元格）+ 失败重试，再确定性拼 HTML。

用于报价单这类"品目跨行、每行一商品"的表：MinerU 把 4 个商品挤进 1 行（编码空格相连），
qwen 自由 HTML 又时而用 <br/> 把多行塞进一格——两者都不可靠。改为结构化抽取 + 校验。
"""
from __future__ import annotations

import html as _html
import json
import re
import sys
import tempfile
from pathlib import Path

import cv2

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from config import ensure_storage  # noqa: E402
from llm_client import LLMError, qwen_vl_chat  # noqa: E402
from udm import UDM  # noqa: E402

QUOTE_COLS = ["序号", "品目", "商品名称", "商品编码", "商品描述",
              "数量", "单价(¥)", "总价(¥)", "套数", "品目总价格(¥)", "备注"]

_SYS = "你是精准的表格识别器，只输出 JSON 数组，不要任何解释或代码块标记。"

_PROMPT = (
    "这是一张报价单表格图片（可能旋转90°；红色印章半透明，其下数字通常可辨）。\n"
    "请逐行识别表格中的**每一个商品行**，输出 JSON 数组，每个商品一个对象。\n"
    "字段固定为：{cols}。\n"
    "严格要求：\n"
    "1) **绝不把多个商品合并进一个对象**；一个对象只描述一行商品；\n"
    "2) 商品编码逐字准确（如 VMS7.0-MGR-PS、VMS7.0-CLT-PS、VMS7.0-CLT-FL-PS、"
    "VMS7.0-CLT-AV-QPS-PWS-36），且每个对象的编码只含一个编码、不得含空格分隔的多个编码；\n"
    "3) 数量/单价/总价均为单个值字符串，印章下看不清填空字符串；\n"
    "4) 同一品目的多行，品目/品目总价格 照常在每个对象里重复填写；\n"
    "5) 末尾若有「最终报价」行，输出对象 {{\"品目\":\"最终报价(¥)\", \"品目总价格(¥)\":\"金额\"}}；\n"
    "6) 只输出 JSON 数组。"
).format(cols="、".join(QUOTE_COLS))


def _parse_json(text: str) -> list[dict]:
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    m = re.search(r"\[[\s\S]*\]", text)
    if m:
        text = m.group(0)
    data = json.loads(text)
    return data if isinstance(data, list) and all(isinstance(row, dict) for row in data) else []


def _num(v) -> float | None:
    s = re.sub(r"[¥￥,，\s元]", "", str(v or ""))
    try:
        return float(s)
    except ValueError:
        return None


def _validate(rows: list[dict], min_products: int = 3) -> tuple[bool, str]:
    codes = []
    for r in rows:
        code = str(r.get("商品编码", "")).strip()
        if not code:
            continue
        if " " in code or "\n" in code or "<br" in code.lower():
            return False, f"编码含多值: {code!r}"
        codes.append(code)
    if len(codes) < min_products:
        return False, f"商品行仅 {len(codes)} 行 (<{min_products})"
    if len(set(codes)) != len(codes):
        return False, f"编码重复: {codes}"
    for r in rows:
        for f in ("数量", "单价(¥)", "总价(¥)"):
            v = str(r.get(f, "")).strip()
            if "<br" in v.lower() or "\n" in v:
                return False, f"{f} 含多值: {v!r}"
        # 算术自洽：总价 = 单价 × 数量（报价表恒成立），不符则判 VLM 错位
        q, u, t = _num(r.get("数量")), _num(r.get("单价(¥)")), _num(r.get("总价(¥)"))
        if q is not None and u is not None and t is not None and q > 0:
            if abs(u * q - t) > max(1.0, t * 0.02):
                return False, f"算术不符 单价×数量≠总价: {u}×{q}≠{t} ({r.get('商品编码')})"
    return True, "ok"


def _build_html(rows: list[dict]) -> str:
    """确定性拼表。品目总价格列对"同品目的连续商品行"用 rowspan 合并为一格，
    避免在每个商品行重复合计价（否则看似每件都等于品目总价）。最终报价行单独保留。
    """
    n = len(rows)
    total_col = "品目总价格(¥)"
    skip_total: set[int] = set()
    span_total: dict[int, int] = {}
    i = 0
    while i < n:
        r = rows[i]
        is_prod = bool(str(r.get("商品编码", "")).strip())
        val = str(r.get(total_col, "") or "").strip()
        pmu = str(r.get("品目", "")).strip()
        if is_prod and val:
            j = i
            while (j + 1 < n
                   and str(rows[j + 1].get("商品编码", "")).strip()
                   and str(rows[j + 1].get(total_col, "") or "").strip() == val
                   and str(rows[j + 1].get("品目", "")).strip() == pmu):
                j += 1
            if j > i:
                span_total[i] = j - i + 1
                skip_total.update(range(i + 1, j + 1))
            i = j + 1
        else:
            i += 1

    out = ["<table>"]
    out.append("<tr>" + "".join(f"<th>{_html.escape(c)}</th>" for c in QUOTE_COLS) + "</tr>")
    for idx, r in enumerate(rows):
        tds = []
        for c in QUOTE_COLS:
            if c == total_col:
                if idx in skip_total:
                    continue
                rs = span_total.get(idx)
                attr = f' rowspan="{rs}"' if rs else ""
                tds.append(f"<td{attr}>{_html.escape(str(r.get(c, '') or ''))}</td>")
            else:
                tds.append(f"<td>{_html.escape(str(r.get(c, '') or ''))}</td>")
        out.append("<tr>" + "".join(tds) + "</tr>")
    out.append("</table>")
    return "".join(out)


_ROT = [
    ("0", None),
    ("90ccw", cv2.ROTATE_90_COUNTERCLOCKWISE),
    ("90cw", cv2.ROTATE_90_CLOCKWISE),
    ("180", cv2.ROTATE_180),
]


def _variants(img_path: Path):
    """依次产出原图与 3 个旋转版本（应对扫描件 90°/180° 旋转）。"""
    yield "0", img_path
    im = cv2.imread(str(img_path))
    if im is None:
        return
    with tempfile.TemporaryDirectory(prefix='docpars-s10-') as temp:
        for tag, code in _ROT[1:]:
            rot = cv2.rotate(im, code)
            out = Path(temp) / f'{tag}.png'
            if cv2.imwrite(str(out), rot):
                yield tag, out


def reread(udm: UDM, targets: set[str], *, min_products: int = 3, retries: int = 2) -> int:
    root = ensure_storage()["root"]
    done = 0
    for page in udm.pages:
        if not page.preview_image:
            continue
        img = (root / page.preview_image).resolve()
        if not img.is_relative_to(root.resolve()) or not img.is_file():
            continue
        for b in page.blocks:
            if b.id not in targets or b.type != "table":
                continue
            best, err, used = None, "no attempt", None
            for tag, variant in _variants(img):
                for _ in range(retries):
                    try:
                        raw = qwen_vl_chat(_PROMPT, variant, system=_SYS, temperature=0)
                        rows = _parse_json(raw)
                    except (LLMError, json.JSONDecodeError, ValueError) as e:
                        err = str(e)[:160]
                        continue
                    ok, msg = _validate(rows, min_products)
                    if ok:
                        best, used = rows, tag
                        break
                    err = msg
                if best is not None:
                    break
            if best is None:
                b.meta["s10_struct_error"] = err
                print(f"  [{b.id}] 校验失败: {err}", flush=True)
                continue
            b.meta.setdefault("original_html", b.html)
            b.html = _build_html(best)
            b.meta["ai_engine"] = "qwen3-vl-plus"
            b.meta["s10_struct_rows"] = len(best)
            b.meta["s10_rotation"] = used
            if "ai_corrected_needs_review" not in b.flags:
                b.flags.append("ai_corrected_needs_review")
            done += 1
            print(f"  [{b.id}] OK 行数={len(best)} 旋转={used}", flush=True)
    udm.provenance.append({"stage": "s10_structured", "fixed": done})
    return done
