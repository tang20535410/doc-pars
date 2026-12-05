"""统一文档模型 (Unified Document Model, UDM)。

所有格式解析后归一化为 UDM；所有问题处理脚本只操作 UDM，从而跨格式通用。
MVP 仅落地 PDF/图片通道的 MinerU → UDM 构建。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Block:
    id: str
    type: str  # paragraph | heading | table | image | equation | other
    text: str = ""
    html: str = ""           # 表格 HTML（table_body）
    img_path: str | None = None
    bbox: list[float] | None = None  # [x0,y0,x1,y1]，缺失时为 None
    confidence: float | None = None
    text_level: int | None = None
    flags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)  # 修复脚本标注（网格尺寸/丢失位置等）


@dataclass
class Page:
    page_no: int
    width: int | None = None
    height: int | None = None
    preview_image: str | None = None  # 源文件该页渲染图（相对 storage 的路径）
    blocks: list[Block] = field(default_factory=list)


@dataclass
class UDM:
    doc_id: str
    name: str
    source_type: str            # pdf | image | word | excel | other
    status: str = "parsing"     # parsing|review_pending|reviewing|reviewed|failed
    markdown: str = ""          # 解析得到的完整 Markdown（full.md）
    pages: list[Page] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    provenance: list[dict] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    def save(self, path: Path) -> None:
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
                temp_path = Path(tmp.name)
                tmp.write(self.to_json())
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    @classmethod
    def load(cls, path: Path) -> "UDM":
        data = json.loads(path.read_text(encoding="utf-8"))
        pages = [
            Page(
                page_no=p["page_no"],
                width=p.get("width"),
                height=p.get("height"),
                preview_image=p.get("preview_image"),
                blocks=[Block(**b) for b in p.get("blocks", [])],
            )
            for p in data.get("pages", [])
        ]
        return cls(
            doc_id=data["doc_id"],
            name=data["name"],
            source_type=data["source_type"],
            status=data.get("status", "parsing"),
            markdown=data.get("markdown", ""),
            pages=pages,
            flags=data.get("flags", []),
            provenance=data.get("provenance", []),
            meta=data.get("meta", {}),
        )


_TYPE_MAP = {
    "text": "paragraph",
    "title": "heading",
    "table": "table",
    "image": "image",
    "equation": "equation",
}


def _find_one(extract_dir: Path, pattern: str) -> Path | None:
    matches = sorted(extract_dir.rglob(pattern))
    return matches[0] if matches else None


def build_udm_from_mineru(
    extract_dir: Path,
    *,
    doc_id: str,
    name: str,
    source_type: str,
) -> UDM:
    """从 MinerU 解压结果构建 UDM。

    解析 *content_list.json（块级内容）与 full.md（完整 Markdown）。
    bbox 字段在 content_list 存在时保留，否则为 None（前端坐标联动降级）。
    [字段结构基于 MinerU output_files 官方文档推断，未对每个版本逐一验证]
    """
    udm = UDM(doc_id=doc_id, name=name, source_type=source_type, status="parsing")

    md_file = _find_one(extract_dir, "full.md")
    if md_file:
        udm.markdown = md_file.read_text(encoding="utf-8", errors="replace")

    content_list_file = _find_one(extract_dir, "*content_list.json")
    pages_map: dict[int, Page] = {}
    if content_list_file:
        items = json.loads(content_list_file.read_text(encoding="utf-8", errors="replace"))
        for idx, item in enumerate(items):
            page_idx = int(item.get("page_idx", 0))
            page = pages_map.setdefault(page_idx, Page(page_no=page_idx + 1))
            raw_type = item.get("type", "text")
            block = Block(
                id=f"b{idx}",
                type=_TYPE_MAP.get(raw_type, "other"),
                text=item.get("text", "") or "",
                html=item.get("table_body", "") or "",
                img_path=item.get("img_path"),
                bbox=item.get("bbox"),
                text_level=item.get("text_level"),
            )
            page.blocks.append(block)

    udm.pages = [pages_map[k] for k in sorted(pages_map)]
    udm.provenance.append({"stage": "parse", "engine": "mineru-vlm", "source": str(extract_dir)})
    return udm
