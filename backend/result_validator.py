"""导出前轻量结果校验器。

不调用模型，仅基于 UDM 结构化内容做确定性检查，降低错单/错表流入 RAG 与填表链路的概率。
校验结果写入 udm.meta["validation"]；export 接口在存在 error 级问题时拒绝导出。
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from udm import UDM

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from table_utils import parse_table  # noqa: E402

_NUM = re.compile(r"[-+]?\d[\d,，.]*")
_CODE_MULTI = re.compile(r"\s{2,}|\n|<br", re.I)


@dataclass
class CheckItem:
    level: str  # error | warning | info
    code: str
    message: str
    block_id: str | None = None
    page_no: int | None = None


@dataclass
class ValidationReport:
    ok: bool
    errors: list[CheckItem] = field(default_factory=list)
    warnings: list[CheckItem] = field(default_factory=list)
    info: list[CheckItem] = field(default_factory=list)

    def to_dict(self) -> dict:
        def _items(xs: list[CheckItem]) -> list[dict]:
            return [
                {
                    "level": x.level,
                    "code": x.code,
                    "message": x.message,
                    "block_id": x.block_id,
                    "page_no": x.page_no,
                }
                for x in xs
            ]

        return {
            "ok": self.ok,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": _items(self.errors),
            "warnings": _items(self.warnings),
            "info": _items(self.info),
        }


def _num(s: str) -> float | None:
    m = _NUM.search(str(s or "").replace("¥", "").replace("￥", "").replace(",", "").replace("，", ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _is_quote_table(html: str) -> bool:
    h = html or ""
    return "商品编码" in h and ("单价" in h or "总价" in h)


def _is_product_list_table(html: str) -> bool:
    h = html or ""
    return "序号" in h and ("产品名称" in h or "名称" in h) and "单价" in h


def _check_quote_table(block_id: str, page_no: int, html: str) -> list[CheckItem]:
    items: list[CheckItem] = []
    grid = parse_table(html)
    if not grid or grid.n_rows < 2:
        items.append(CheckItem("error", "quote_too_few_rows", "报价表行数过少", block_id, page_no))
        return items

    header = " ".join(grid.matrix[0])
    col_idx = {name: i for i, name in enumerate(grid.matrix[0])}
    need = ["商品编码", "数量", "单价(¥)", "总价(¥)"]
    for n in need:
        if n not in col_idx and n.replace("(¥)", "") not in header:
            items.append(CheckItem("warning", "quote_missing_col", f"报价表缺少列: {n}", block_id, page_no))

    codes: list[str] = []
    product_rows = 0
    for row in grid.matrix[1:]:
        joined = " ".join(row)
        if "最终报价" in joined:
            continue
        code = ""
        if "商品编码" in col_idx:
            code = row[col_idx["商品编码"]].strip()
        if not code:
            continue
        if _CODE_MULTI.search(code):
            items.append(CheckItem("error", "quote_code_multi", f"商品编码含多值: {code!r}", block_id, page_no))
        codes.append(code)
        product_rows += 1

        q_col = col_idx.get("数量")
        u_col = col_idx.get("单价(¥)") or col_idx.get("单价")
        t_col = col_idx.get("总价(¥)") or col_idx.get("总价")
        if q_col is None or u_col is None or t_col is None:
            continue
        q, u, t = _num(row[q_col]), _num(row[u_col]), _num(row[t_col])
        if q is not None and u is not None and t is not None and q > 0:
            if abs(u * q - t) > max(1.0, abs(t) * 0.02):
                items.append(CheckItem(
                    "error", "quote_arithmetic",
                    f"总价≠单价×数量: {code} {u}×{q}≠{t}",
                    block_id, page_no,
                ))

    if product_rows < 2:
        items.append(CheckItem("error", "quote_few_products", f"报价表有效商品行仅 {product_rows} 行", block_id, page_no))
    if codes and len(set(codes)) != len(codes):
        items.append(CheckItem("error", "quote_code_dup", "商品编码重复", block_id, page_no))
    return items


def _check_product_list(block_id: str, page_no: int, html: str) -> list[CheckItem]:
    items: list[CheckItem] = []
    grid = parse_table(html)
    if not grid or grid.n_rows < 2:
        return items
    col_idx = {name: i for i, name in enumerate(grid.matrix[0])}
    if "序号" not in col_idx:
        return items
    si = col_idx["序号"]
    nums: list[int] = []
    for row in grid.matrix[1:]:
        v = row[si].strip()
        if not v or not v.isdigit():
            continue
        nums.append(int(v))
    if len(nums) >= 2:
        nums_sorted = sorted(set(nums))
        gaps = [nums_sorted[i] + 1 for i in range(len(nums_sorted) - 1) if nums_sorted[i + 1] - nums_sorted[i] > 1]
        if gaps:
            items.append(CheckItem(
                "warning", "serial_gap",
                f"序号不连续，缺失: {gaps[:5]}",
                block_id, page_no,
            ))
    return items


def validate(udm: UDM) -> ValidationReport:
    """扫描 UDM，返回校验报告并写入 udm.meta['validation']。"""
    report = ValidationReport(ok=True)
    quote_tables = 0

    for page in udm.pages:
        for block in page.blocks:
            if block.type != "table" or not block.html:
                continue
            html = block.html
            if _is_quote_table(html):
                quote_tables += 1
                for item in _check_quote_table(block.id, page.page_no, html):
                    (report.errors if item.level == "error" else report.warnings).append(item)
            elif _is_product_list_table(html):
                for item in _check_product_list(block.id, page.page_no, html):
                    (report.errors if item.level == "error" else report.warnings).append(item)

            if "table_col_inconsistent" in block.flags:
                report.warnings.append(CheckItem(
                    "warning", "table_col_inconsistent",
                    "表格列宽不一致，可能错列/错并",
                    block.id, page.page_no,
                ))
            if "table_has_image_cell" in block.flags:
                report.warnings.append(CheckItem(
                    "warning", "table_has_image_cell",
                    "表格含图片单元格，可能有遮挡丢失",
                    block.id, page.page_no,
                ))

            if "ai_corrected_needs_review" in block.flags:
                report.warnings.append(CheckItem(
                    "warning", "ai_pending_review",
                    "AI 修复块尚未采纳/还原",
                    block.id, page.page_no,
                ))

    if "seal_removed_needs_human_check" in udm.flags:
        report.warnings.append(CheckItem(
            "warning", "seal_needs_check",
            "文档经过去章预处理，印章遮盖区域需人工核对",
        ))

    pending_ai = sum(
        1 for p in udm.pages for b in p.blocks if "ai_corrected_needs_review" in b.flags
    )
    if pending_ai:
        report.info.append(CheckItem(
            "info", "ai_blocks_pending",
            f"仍有 {pending_ai} 个 AI 块待审核",
        ))

    report.ok = len(report.errors) == 0
    udm.meta["validation"] = report.to_dict()
    udm.provenance.append({
        "stage": "validation",
        "script": "result_validator",
        "ok": report.ok,
        "errors": len(report.errors),
        "warnings": len(report.warnings),
    })
    return report
