"""S10 表格视觉重读：对结构异常的表格用 qwen3-vl-plus 看图重出 HTML。

原则（防幻觉）：
- 自门控：仅处理当前 _table_flags 非空（错行/错列/误合并/缺体）且所在页有源预览图的表格。
  office 原生表（无预览图、结构本已准确）自动跳过。
- 视觉重读：把源页图 + 当前 OCR 表格 HTML 一起给模型，要求按图修正结构。
- 严禁编造单元格内容；不确定留空并保留原值语义。
- 永不覆盖原文：原 HTML 存入 meta['original_html']，结果打 flag 供人工核对。
- 数量上限，控成本。

用法：python scripts/s10_vlm_table.py <udm.json>
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from config import ensure_storage  # noqa: E402
from llm_client import LLMError, qwen_vl_chat  # noqa: E402
from table_utils import analyze_columns  # noqa: E402
from udm import UDM  # noqa: E402

MAX_TABLES = 20  # 单文档上限，控成本

# 触发视觉重读的标记（除"列不一致"外）：印章/图形遮挡丢字等
_SUSPECT_FLAGS = {"table_has_image_cell"}

_PROMPT = (
    "下图是文档某页经过去章预处理后的渲染图（页面可能被旋转90°；红色印章已淡化，"
    "其下字迹通常可辨）。\n"
    "下面的 HTML 是该页一个表格的 OCR 结果，**其中文字/编码大多准确**，但可能存在：被印章遮盖处"
    "被输出成图片(<img>)导致产品名称/商品大类等文字丢失、应分开的列被错误合并、应跨行合并(rowspan)却没合并。\n"
    "请以该 HTML 为基准、对照图片输出修正后的完整表格 HTML：\n"
    "1) **务必原样保留** HTML 中已有的型号/编码/字母数字串，不要改写；\n"
    "2) 重点补全 <img> 处的产品名称、商品大类等被印章遮挡的文字（两列分开填，勿把「报价名称」误填进商品大类）；\n"
    "3) 仅补全图片中可见、但 HTML 缺失的内容；\n"
    "4) 把错误合并的列按真实表头拆开；同一项跨多行用 rowspan 合并；\n"
    "5) 图片中确实看不清的，保留原 OCR 值或填 [不可辨认]，**绝不编造**；\n"
    "6) 只输出 <table>...</table>，无解释、无代码块标记。\n\n"
    "基准表格 HTML：\n{html}"
)


def _page_vlm_image(udm: UDM, page, root: Path) -> Path | None:
    """优先用去章后页面图（印章下文字更易辨认），否则用源预览图。"""
    deseal = udm.meta.get("deseal_pages") or []
    idx = page.page_no - 1
    if 0 <= idx < len(deseal):
        p = (root / deseal[idx]).resolve()
        if p.is_relative_to(root.resolve()) and p.is_file():
            return p
    if page.preview_image:
        p = (root / page.preview_image).resolve()
        if p.is_relative_to(root.resolve()) and p.is_file():
            return p
    return None


def _anchor_html(b) -> str:
    """视觉重读锚点：优先含 <img> 的原始 OCR，便于模型知道哪里丢字。"""
    orig = b.meta.get("original_html", "")
    if orig and "<img" in orig.lower():
        return orig
    return b.html or orig


def _needs_reread(b, targets) -> bool:
    if targets is not None:
        return b.id in targets
    if not analyze_columns(b.html)[0]:
        return True  # 列不一致
    if _SUSPECT_FLAGS.intersection(b.flags):
        return True
    orig = b.meta.get("original_html", "")
    return bool(orig and "<img" in orig.lower())


def _is_quote_table(html: str) -> bool:
    h = html or ""
    return "商品编码" in h and ("单价" in h or "总价" in h)


def _extract_table(text: str) -> str:
    if not text:
        return ""
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    m = re.search(r"<table[\s\S]*?</table>", text, flags=re.IGNORECASE)
    return m.group(0) if m else ""


def process(udm: UDM, *, max_tables: int = MAX_TABLES, targets: set | None = None) -> int:
    """就地视觉重读 UDM 中的异常表格，返回处理块数。

    targets 为 None 时按自门控（列不一致 / 印章遮挡等）选表；
    传入 block id 集合时，仅重读这些指定表（用于人工定位的疑难表）。
    """
    root = ensure_storage()["root"]
    done = 0
    attempts = 0
    for page in udm.pages:
        img_path = _page_vlm_image(udm, page, root)
        if img_path is None:
            continue  # 无源图（如 office 原生表）跳过
        for b in page.blocks:
            if attempts >= max_tables:
                break
            if b.type != "table" or not b.html:
                continue
            if not _needs_reread(b, targets):
                continue
            if 'ai_corrected_needs_review' in b.flags:
                continue
            attempts += 1
            anchor = _anchor_html(b)
            # 报价类表（含 商品编码 + 单价/总价）走结构化重读（JSON行+校验+旋转+算术自洽），
            # 远比自由 HTML 重读可靠（避免多行挤一格/丢行）。
            if _is_quote_table(anchor):
                from s10_structured import reread as _struct_reread
                done += _struct_reread(udm, {b.id}, min_products=2)
                continue
            try:
                out = qwen_vl_chat(_PROMPT.format(html=anchor), img_path)
            except LLMError as err:
                b.meta["s10_error"] = str(err)[:200]
                continue
            new_html = _extract_table(out)
            if not new_html or new_html == b.html:
                continue
            if "original_html" not in b.meta:
                b.meta["original_html"] = b.html
            b.html = new_html
            b.flags = [f for f in b.flags if f != "table_has_image_cell"]
            if "<img" not in new_html.lower():
                b.flags = [f for f in b.flags if f != "table_has_image_cell"]
            if "ai_corrected_needs_review" not in b.flags:
                b.flags.append("ai_corrected_needs_review")
            b.meta["ai_engine"] = "qwen3-vl-plus"
            b.meta["s10_image"] = str(img_path.relative_to(root)).replace("\\", "/")
            done += 1

    udm.provenance.append({"stage": "s10_vlm_table", "engine": "qwen3-vl-plus", "fixed": done})
    return done


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s10_vlm_table.py <udm.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    udm = UDM.load(path)
    n = process(udm)
    udm.save(path)
    print(f"S10 视觉重读 {n} 表: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
