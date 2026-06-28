"""S11 表格结构重组（规则类，保留 MinerU 原文，零模型调用）。

针对 MinerU 两类结构错误（文本正确但归属/合并错）：
  - 未合并续行：同一行项被拆成多行，序号/名称列重复或留空（如 HZA-24-1647）。
    → 按"键列(序号)"分组，把同组多行各列去重拼接为一行（rowspan 语义还原为单行）。
  - 跨页碎片：长单元格被分页切断，续写文本变成独立小表且落错列、丢序号（如 HZA-20-1273）。
    → 把"首格为空"的续写行文本拼回上一主表最后一行的最长文本单元格。

原则：只重排/拼接已有文本，绝不新增或改写内容；原 HTML 存 meta，打标人工核对。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from table_utils import matrix_to_html, origin_matrix, parse_table  # noqa: E402
from udm import UDM  # noqa: E402

_SUBTOTAL = ("小计", "合计", "总价", "总计", "合 计", "总 计")


def _iter_tables(udm: UDM):
    for page in udm.pages:
        for b in page.blocks:
            if b.type == "table" and b.html:
                yield page, b


def _is_subtotal(row: list[str]) -> bool:
    joined = "".join(row)
    return any(k in joined for k in _SUBTOTAL)


def _join_distinct(values: list[str]) -> str:
    out: list[str] = []
    for v in values:
        v = v.strip()
        if v and (not out or out[-1] != v):
            out.append(v)
    return " ".join(out)


# ---------------- 续行键列前向填充（rowspan 展开，无损）----------------
def fill_rowspan_keys(udm: UDM, *, fill_cols: int = 2) -> int:
    """把因 MinerU 未应用 rowspan 而留空的"前导键列"（序号/名称）前向填充到续行。

    这是**无损**修复：只把上一行的序号/名称复制到本行前导空格，使每行可独立归属，
    既修好 1647 的孤儿续行，也修好图片14 那种"每条规格自成一行"的表——
    且绝不拼接/丢弃任何单元格内容（区别于会丢配对关系的"合并"）。
    仅对"序号型"行项表生效（键列多为数字）；标签-值表/财务表跳过。
    """
    n = 0
    for _page, b in _iter_tables(udm):
        m = origin_matrix(b.html)
        if not m or len(m) < 3 or len(m[0]) < 3:
            continue
        ncols = len(m[0])
        keys = [r[0].strip() for r in m[1:] if r[0].strip() and not _is_subtotal(r)]
        digits = [k for k in keys if k.isdigit()]
        if not keys or len(digits) / len(keys) < 0.6:
            continue
        last = [""] * ncols
        out = [m[0]]  # 表头原样
        changed = False
        for r in m[1:]:
            row = list(r)
            if not _is_subtotal(row):
                c = 0
                while c < ncols and not row[c].strip():
                    if c < fill_cols and last[c]:
                        row[c] = last[c]
                        changed = True
                        c += 1
                    else:
                        break
            out.append(row)
            for i, v in enumerate(row):
                if v.strip():
                    last[i] = v.strip()
        if not changed:
            continue
        b.meta.setdefault("original_html", b.html)
        b.html = matrix_to_html(out, header_first_row=True)
        if "table_keys_filled_s11" not in b.flags:
            b.flags.append("table_keys_filled_s11")
        n += 1
    udm.provenance.append({"stage": "repair", "script": "s11_fill_keys", "tables": n})
    return n


def _is_continuation_fragment(m: list[list[str]]) -> bool:
    """首个数据行的键列(0列)为空 → 该表疑似上一页续写碎片。"""
    if not m:
        return False
    return not m[0][0].strip()


def _longest_cell_index(row: list[str]) -> int:
    best, blen = 0, -1
    for i, c in enumerate(row):
        if len(c.strip()) > blen:
            best, blen = i, len(c.strip())
    return best


# ---------------- 跨页碎片拼接（1273）----------------
def stitch_cross_page(udm: UDM) -> int:
    tables = list(_iter_tables(udm))
    last_main = None  # (page, block, matrix)
    n = 0
    for _page, b in tables:
        m = origin_matrix(b.html)
        if not m:
            continue
        cross = (
            last_main is not None
            and _page.page_no and last_main[0].page_no
            and _page.page_no > last_main[0].page_no
        )
        if _is_continuation_fragment(m) and cross:
            lp, lb, lm = last_main
            # 消费前导"键列为空"的续写行，拼到上一主表最后一行的最长文本单元格
            consumed: list[str] = []
            rest: list[list[str]] = []
            stop = False
            for row in m:
                if (not stop) and (not row[0].strip()) and not _is_subtotal(row):
                    txt = " ".join(c.strip() for c in row if c.strip())
                    if txt:
                        consumed.append(txt)
                else:
                    stop = True
                    rest.append(row)
            if consumed:
                tgt = _longest_cell_index(lm[-1])
                lb.meta.setdefault("original_html", lb.html)
                lm[-1][tgt] = (lm[-1][tgt].strip() + " " + " ".join(consumed)).strip()
                lb.html = matrix_to_html(lm, header_first_row=True)
                if "table_cross_page_merged_s11" not in lb.flags:
                    lb.flags.append("table_cross_page_merged_s11")
                if "ai_corrected_needs_review" not in lb.flags:
                    lb.flags.append("ai_corrected_needs_review")
                n += 1
                # 重写当前碎片块：去掉已消费行；若空则置最小占位
                b.meta.setdefault("original_html", b.html)
                if rest:
                    b.html = matrix_to_html(rest, header_first_row=False)
                else:
                    b.html = "<table></table>"
                    if "table_fragment_consumed_s11" not in b.flags:
                        b.flags.append("table_fragment_consumed_s11")
                # 碎片消费后，rest 里若含新主行(序号)，更新 last_main 为该碎片
                if rest and rest[-1][0].strip():
                    last_main = (_page, b, origin_matrix(b.html))
            continue
        # 主表：更新 last_main
        g = parse_table(b.html)
        if g and g.n_cols >= 4:
            last_main = (_page, b, m)
    udm.provenance.append({"stage": "repair", "script": "s11_stitch_cross_page", "merges": n})
    return n


def process(udm: UDM) -> int:
    a = fill_rowspan_keys(udm)
    b = stitch_cross_page(udm)
    return a + b


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s11_table_structure.py <udm.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    udm = UDM.load(path)
    n = process(udm)
    udm.save(path)
    print(f"S11 结构重组 {n} 处: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
