"""UDM 派生统计（写入文档记录，避免列表接口重复读盘）。"""

from __future__ import annotations

from udm import UDM


def table_count(udm: UDM) -> int:
    return sum(1 for page in udm.pages for block in page.blocks if block.type == "table")


def record_fields_from_udm(udm: UDM) -> dict:
    return {
        "page_count": len(udm.pages),
        "table_count": table_count(udm),
        "suspect_blocks": udm.meta.get("suspect_blocks", 0),
        "flags": udm.flags,
    }
