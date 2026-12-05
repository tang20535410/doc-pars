"""S8 质量检测器：扫描 UDM，给可疑块打标，驱动人工审核。

MVP 检测项：
  - garbled        文字乱码（非法/替换字符比例过高、可读字符占比过低）
  - empty_block    解析为空的文本块
  - table_suspect  表格 HTML 缺失或行列异常
所有阈值为经验值 [行业共识/估算]，可按场景在 config 调整。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from udm import UDM

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from table_utils import analyze_columns  # noqa: E402

# 可读字符：中日韩、拉丁字母、数字、常见标点、空白
_READABLE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7a3"
    r"A-Za-z0-9\s，。、；：？！“”‘’（）《》【】—…·.,;:?!\"'()\[\]{}<>/\\\-+*=%@#&~`|$^]"
)
_REPLACEMENT_CHARS = ("\ufffd", "\x00")


def garbled_ratio(text: str) -> float:
    """返回不可读字符比例（0~1）。"""
    if not text:
        return 0.0
    stripped = text.strip()
    if not stripped:
        return 0.0
    readable = len(_READABLE.findall(stripped))
    return 1.0 - readable / len(stripped)


def _table_flags(html: str) -> list[str]:
    flags: list[str] = []
    if not html or "<table" not in html.lower():
        flags.append("table_body_missing")
        return flags
    rows = re.split(r"<tr", html, flags=re.IGNORECASE)[1:]
    if len(rows) <= 1:
        flags.append("table_too_few_rows")
    # 行宽同时计入 colspan 与 rowspan 跨行覆盖；不一致才判错列/错并，
    # 避免把含合并单元格的规整表误报（修复了 rowspan 误触发）。
    consistent, _widths, _ncols = analyze_columns(html)
    if not consistent:
        flags.append("table_col_inconsistent")
    # 单元格内嵌图片：通常是印章/图形遮挡导致 MinerU 未 OCR 出文本，
    # 内容可能丢失，路由人工核对（并作为 S10 视觉重读候选）。
    if "<img" in html.lower():
        flags.append("table_has_image_cell")
    return flags


def check(udm: UDM, *, garbled_thresh: float = 0.25) -> UDM:
    """就地为 UDM 各块写入 flags，并在文档级汇总。返回同一对象。"""
    doc_flags: set[str] = {f for f in udm.flags if f == 'seal_removed_needs_human_check'}
    suspect_count = 0

    for page in udm.pages:
        for block in page.blocks:
            block.flags = [f for f in block.flags if f not in {
                "garbled", "empty_block", "table_body_missing",
                "table_too_few_rows", "table_col_inconsistent", "table_has_image_cell",
            }]  # 幂等：重算前清旧标
            if block.type == "table":
                tflags = _table_flags(block.html)
                block.flags.extend(tflags)
                if tflags:
                    suspect_count += 1
                    doc_flags.update(tflags)
            else:
                if block.type in {"paragraph", "heading"} and not block.text.strip():
                    block.flags.append("empty_block")
                    suspect_count += 1
                    doc_flags.add("empty_block")
                else:
                    gr = garbled_ratio(block.text)
                    if gr >= garbled_thresh:
                        block.flags.append("garbled")
                        block.confidence = round(1.0 - gr, 3)
                        suspect_count += 1
                        doc_flags.add("garbled")

    doc_flags.update(f for p in udm.pages for b in p.blocks for f in b.flags)
    udm.flags = sorted(doc_flags)
    udm.meta["suspect_blocks"] = suspect_count
    udm.provenance.append({"stage": "quality_check", "script": "s8_quality", "suspects": suspect_count})
    return udm
