"""表格修复核心（S3–S7），作用于 UDM 表格块的 HTML→矩形网格。

边界声明（遵循不臆造原则）：
  - 本模块仅做**结构层**修复：展开合并、去全空行/列、检测丢失与乱码并打标。
  - 真正的几何「错行/错列」重排需要单元格 bbox（MinerU model.json），本期未接入；
    因此 S3/S4 以「规整矩形化 + 异常打标」为主，无法保证还原原始物理排版。
  - 任何不确定项一律打标，路由人工核对，绝不编造单元格内容。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from quality import garbled_ratio  # noqa: E402
from table_utils import analyze_columns, matrix_to_html, origin_matrix, parse_table  # noqa: E402
from udm import UDM  # noqa: E402

_NUM = re.compile(r"^[\s¥$€￥]*[-+]?[\d,]+(\.\d+)?\s*[%元¥$]?\s*$")


def _iter_tables(udm: UDM):
    for page in udm.pages:
        for block in page.blocks:
            if block.type == "table" and block.html:
                yield block


def _is_inconsistent(html: str) -> bool:
    """列宽（含 rowspan 跨行覆盖）是否不一致，即真·错行/错列/误合并。"""
    return not analyze_columns(html)[0]


def _save_original(block) -> None:
    if "original_html" not in block.meta:
        block.meta["original_html"] = block.html


# ---------------- S5 错误合并：仅对错列表展开，且不复制合并内容 ----------------
def s5_merge(udm: UDM) -> UDM:
    """仅对**真·列不一致**的表做展开规整；规整表保持原 HTML 不动。

    展开用非复制矩阵（origin_matrix）：合并文本只留原格，避免把 rowspan 合计
    复制到每行造成数据失真。原 HTML 备份到 meta.original_html 供人工还原。
    """
    n = 0
    for block in _iter_tables(udm):
        if not _is_inconsistent(block.html):
            continue  # 规整表（含正确的合并表头）不动
        grid = parse_table(block.html)
        if not grid:
            continue
        _save_original(block)
        block.html = matrix_to_html(origin_matrix(block.html), header_first_row=True)
        block.meta["grid"] = {"rows": grid.n_rows, "cols": grid.n_cols}
        block.flags = [f for f in block.flags if f != "table_col_inconsistent"]
        _add(block, "table_unmerged_s5")
        n += 1
    udm.provenance.append({"stage": "repair", "script": "s5_table_merge", "tables_unmerged": n})
    return udm


# ---------------- S3 错行：仅对错列表去全空行（非复制重排）；规整表只检测 ----------------
def s3_row(udm: UDM) -> UDM:
    n = 0
    for block in _iter_tables(udm):
        grid = parse_table(block.html)
        if not grid:
            continue
        # 检测疑似错分行（仅打标，不改内容）
        suspect = sum(
            1 for r in grid.matrix
            if grid.n_cols >= 3 and sum(1 for c in r if c.strip()) == 1
        )
        if suspect:
            block.meta.setdefault("repair", {})["s3"] = {"suspect_rows": suspect}
            _add(block, "table_row_suspect")
            n += 1
        # 去全空行只在错列表上重排，且用非复制矩阵，避免破坏正确合并
        if _is_inconsistent(block.html):
            om = origin_matrix(block.html)
            kept = [r for r in om if any(c.strip() for c in r)]
            if len(kept) < len(om):
                _save_original(block)
                block.html = matrix_to_html(kept, header_first_row=True)
                block.meta.setdefault("repair", {})["s3"] = {
                    **block.meta.get("repair", {}).get("s3", {}),
                    "empty_rows_removed": len(om) - len(kept),
                }
    udm.provenance.append({"stage": "repair", "script": "s3_table_row", "tables_touched": n})
    return udm


# ---------------- S4 错列：仅对错列表去全空列（非复制重排）----------------
def s4_col(udm: UDM) -> UDM:
    n = 0
    for block in _iter_tables(udm):
        if not _is_inconsistent(block.html):
            continue  # 规整表不动，避免误删合法空列（如空"备注"列）
        om = origin_matrix(block.html)
        if not om or not om[0]:
            continue
        ncols = len(om[0])
        keep = [c for c in range(ncols) if any(row[c].strip() for row in om)]
        removed = ncols - len(keep)
        if removed:
            _save_original(block)
            matrix = [[row[c] for c in keep] for row in om]
            block.html = matrix_to_html(matrix, header_first_row=True)
            block.meta.setdefault("repair", {})["s4"] = {"empty_cols_removed": removed}
            _add(block, "table_col_cleaned_s4")
            n += 1
    udm.provenance.append({"stage": "repair", "script": "s4_table_col", "tables_touched": n})
    return udm


# ---------------- S6 内容丢失：检测内部空洞单元格并打标 ----------------
def s6_missing(udm: UDM) -> UDM:
    n = 0
    for block in _iter_tables(udm):
        grid = parse_table(block.html)
        if not grid or grid.n_rows < 2:
            continue
        missing = []
        for r in range(1, grid.n_rows):  # 跳过表头行
            for c in range(grid.n_cols):
                if not grid.matrix[r][c].strip():
                    missing.append([r, c])
        total = max(1, (grid.n_rows - 1) * grid.n_cols)
        ratio = len(missing) / total
        if missing:
            block.meta.setdefault("repair", {})["s6"] = {"missing_cells": missing[:200], "missing_ratio": round(ratio, 3)}
            if ratio >= 0.15:
                _add(block, "table_missing_cells")
                n += 1
    udm.provenance.append({"stage": "repair", "script": "s6_table_missing", "tables_flagged": n})
    return udm


# ---------------- S7 表格乱码：单元格级乱码 + 列类型一致性 ----------------
def s7_garbled(udm: UDM, *, thresh: float = 0.3) -> UDM:
    n = 0
    for block in _iter_tables(udm):
        grid = parse_table(block.html)
        if not grid:
            continue
        bad = []
        for r in range(grid.n_rows):
            for c in range(grid.n_cols):
                cell = grid.matrix[r][c]
                if cell.strip() and garbled_ratio(cell) >= thresh:
                    bad.append([r, c])
        # 列类型一致性：某列多数为数字，少数非数字且含乱码 → 可疑
        type_outliers = []
        for c in range(grid.n_cols):
            col = [grid.matrix[r][c] for r in range(1, grid.n_rows) if grid.matrix[r][c].strip()]
            if len(col) >= 3:
                num = sum(1 for v in col if _NUM.match(v))
                if num / len(col) >= 0.7:
                    for r in range(1, grid.n_rows):
                        v = grid.matrix[r][c]
                        if v.strip() and not _NUM.match(v) and garbled_ratio(v) > 0:
                            type_outliers.append([r, c])
        if bad or type_outliers:
            block.meta.setdefault("repair", {})["s7"] = {"garbled_cells": bad[:200], "type_outliers": type_outliers[:200]}
            _add(block, "table_cell_garbled")
            n += 1
    udm.provenance.append({"stage": "repair", "script": "s7_table_garbled", "tables_flagged": n})
    return udm


def _add(block, flag: str) -> None:
    if flag not in block.flags:
        block.flags.append(flag)


# 名称 → 函数 映射（供 repair.py / CLI 使用）
TABLE_REPAIRS = {
    "s3": s3_row,
    "s4": s4_col,
    "s5": s5_merge,
    "s6": s6_missing,
    "s7": s7_garbled,
}
