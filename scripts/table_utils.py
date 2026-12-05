"""表格工具：MinerU 表格 HTML ↔ 矩形矩阵网格（展开 colspan/rowspan）。

供 S3–S7 表格修复脚本共用。仅做结构层处理，不依赖 bbox，也不做重 OCR。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser


@dataclass
class RawCell:
    text: str
    colspan: int = 1
    rowspan: int = 1
    is_header: bool = False


class _TableParser(HTMLParser):
    """解析单个 <table> 的 <tr>/<td>/<th>，得到每行的 RawCell 列表。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[RawCell]] = []
        self._cur: list[RawCell] | None = None
        self._cell: RawCell | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self._cur = []
        elif tag in ("td", "th") and self._cur is not None:
            a = {k.lower(): (v or "") for k, v in attrs}
            self._flush_cell()
            self._cell = RawCell(
                text="",
                colspan=_to_int(a.get("colspan"), 1),
                rowspan=_to_int(a.get("rowspan"), 1),
                is_header=(tag == "th"),
            )
            self._buf = []
        elif tag == "br":
            self._buf.append(" ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th"):
            self._flush_cell()
        elif tag == "tr" and self._cur is not None:
            self._flush_cell()
            self.rows.append(self._cur)
            self._cur = None

    def handle_data(self, data):
        if self._cell is not None:
            self._buf.append(data)

    def _flush_cell(self):
        if self._cell is not None and self._cur is not None:
            self._cell.text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self._cur.append(self._cell)
            self._cell = None
            self._buf = []


def _to_int(v, default: int) -> int:
    try:
        n = int(str(v).strip())
        if n > 1000:
            raise ValueError('表格合并跨度超过限制')
        return n if n > 0 else default
    except (TypeError, ValueError):
        if str(v).strip().isdigit() and len(str(v).strip()) > 3:
            raise ValueError('表格合并跨度超过限制')
        return default


@dataclass
class Grid:
    matrix: list[list[str]]                  # 矩形化后的文本矩阵
    raw_rows: list[list[RawCell]] = field(default_factory=list)
    had_spans: bool = False                  # 原表是否存在合并单元格
    ragged: bool = False                     # 原各行有效列数是否不一致

    @property
    def n_rows(self) -> int:
        return len(self.matrix)

    @property
    def n_cols(self) -> int:
        return len(self.matrix[0]) if self.matrix else 0


def parse_table(html: str) -> Grid | None:
    """把表格 HTML 解析为矩形网格。失败或非表格返回 None。"""
    if not html or "<table" not in html.lower():
        return None
    p = _TableParser()
    p.feed(html)
    rows = p.rows
    if not rows:
        return None

    had_spans = any(c.colspan > 1 or c.rowspan > 1 for row in rows for c in row)
    eff_counts = [sum(c.colspan for c in row) for row in rows if row]
    ragged = len(set(eff_counts)) > 1 if eff_counts else False

    matrix = _build_matrix(rows)
    return Grid(matrix=matrix, raw_rows=rows, had_spans=had_spans, ragged=ragged)


def analyze_columns(html: str) -> tuple[bool, list[int], int]:
    """计算各行有效列宽（同时计入 colspan 与 rowspan 跨行覆盖）。

    返回 (是否一致, 各行宽列表, 总列数)。
    与朴素的"只数 colspan"不同：被上方 rowspan 覆盖的列也计入当前行宽，
    因此含合并单元格的规整表不会被误判为错列。
    """
    if not html or "<table" not in html.lower():
        return True, [], 0
    p = _TableParser()
    p.feed(html)
    rows = p.rows
    if not rows:
        return True, [], 0

    carry: dict[int, int] = {}  # col -> 剩余跨行数
    widths: list[int] = []
    for cells in rows:
        if not cells and not carry:
            continue
        # 行宽 = 上方 rowspan 覆盖到本行的列数 + 本行自有单元格的 colspan 之和
        widths.append(len(carry) + sum(c.colspan for c in cells))
        # 推进 carry：先把已有 carry 计数减一、过期的删除
        nxt = {col: rem - 1 for col, rem in carry.items() if rem - 1 > 0}
        # 放置本行自有单元格（跳过被 carry 占用的列），登记新的 rowspan
        cur = 0
        for cell in cells:
            while cur in carry:
                cur += 1
            for _ in range(cell.colspan):
                if cell.rowspan > 1:
                    nxt[cur] = cell.rowspan - 1
                cur += 1
        carry = nxt

    consistent = len(set(widths)) <= 1 if widths else True
    return consistent, widths, (max(widths) if widths else 0)


def _build_matrix(rows: list[list[RawCell]]) -> list[list[str]]:
    """按 colspan/rowspan 放置到矩形矩阵，合并单元格复制其文本。"""
    grid: list[dict[int, str]] = []
    carry: dict[int, list] = {}  # col -> [remaining_rows, text]
    for cells in rows:
        result: dict[int, str] = {}
        idx = 0
        c = 0
        guard = 0
        while idx < len(cells) or any(col >= c for col in carry):
            guard += 1
            if guard > 10000:
                break
            if c in carry:
                rem, text = carry[c]
                result[c] = text
                rem -= 1
                if rem > 0:
                    carry[c] = [rem, text]
                else:
                    del carry[c]
                c += 1
                continue
            if idx < len(cells):
                cell = cells[idx]
                idx += 1
                for k in range(cell.colspan):
                    result[c + k] = cell.text
                    if cell.rowspan > 1:
                        carry[c + k] = [cell.rowspan - 1, cell.text]
                c += cell.colspan
                continue
            break
        grid.append(result)

    ncols = max((max(r.keys()) + 1 if r else 0) for r in grid) if grid else 0
    if len(grid) * ncols > 1000000:
        raise ValueError("表格展开超过 100 万单元格限制")
    return [[r.get(c, "") for c in range(ncols)] for r in grid]


def origin_matrix(html: str) -> list[list[str]]:
    """非复制式矩形化：合并单元格文本只保留在左上原格，被跨越的格留空。

    与 parse_table().matrix（复制式，用于占位分析）不同：本函数用于**重排渲染**，
    避免把 rowspan 的合计/表头复制到每一行造成数据失真（如把"总价"塞进每个产品行）。
    """
    p = _TableParser()
    p.feed(html)
    rows = p.rows
    if not rows:
        return []
    grid: list[dict[int, str]] = []
    carry: dict[int, int] = {}  # col -> 剩余跨行数（不带文本）
    for cells in rows:
        result: dict[int, str] = {}
        idx = 0
        c = 0
        guard = 0
        while idx < len(cells) or any(col >= c for col in carry):
            guard += 1
            if guard > 10000:
                break
            if c in carry:
                result[c] = ""  # 被上方 rowspan 跨越，留空（不复制）
                rem = carry[c] - 1
                if rem > 0:
                    carry[c] = rem
                else:
                    del carry[c]
                c += 1
                continue
            if idx < len(cells):
                cell = cells[idx]
                idx += 1
                for k in range(cell.colspan):
                    result[c + k] = cell.text if k == 0 else ""  # colspan 仅首格留文本
                    if cell.rowspan > 1:
                        carry[c + k] = cell.rowspan - 1
                c += cell.colspan
                continue
            break
        grid.append(result)
    ncols = max((max(r.keys()) + 1 if r else 0) for r in grid) if grid else 0
    if len(grid) * ncols > 1000000:
        raise ValueError("表格展开超过 100 万单元格限制")
    return [[r.get(c, "") for c in range(ncols)] for r in grid]


def matrix_to_html(matrix: list[list[str]], *, header_first_row: bool = False) -> str:
    """把矩形矩阵转回规整 HTML（无合并单元格）。"""
    out = ["<table>"]
    for i, row in enumerate(matrix):
        out.append("<tr>")
        tag = "th" if (header_first_row and i == 0) else "td"
        for cell in row:
            out.append(f"<{tag}>{_escape(cell)}</{tag}>")
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


def _escape(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
