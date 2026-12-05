"""Word / Excel 解析通道。

- Word(.docx)：混合管线
    python-docx 按文档顺序提取 段落(含标题级别) + 表格(→HTML)；
    内嵌图片 → S1 去章 → MinerU 图片解析(OCR/表格) → 作为图片块插入原位置。
    文字与表格走本地解析（无损、可控），仅图片走云端 OCR。
- Excel(.xlsx)：原生 openpyxl
    逐 sheet 结构化，保留合并单元格（顶左取值）与公式缓存值(data_only)。
- 旧格式 .doc/.xls：不在此模块，pipeline 直接交给 MinerU。

输出：UDM（Markdown + 结构化块）。源文件结构预览写入 udm.meta['source_html']。
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "scripts"))

from config import ensure_storage  # noqa: E402
from security import public_storage_url  # noqa: E402
from udm import UDM, Block, Page  # noqa: E402

IMG_OCR_MIN_BYTES = 8000   # 小于此大小的图片(图标/线条)不送 MinerU
IMG_OCR_MAX_COUNT = 12     # 单文档送 MinerU 的图片数量上限（控成本/时延）


# ===================== Word =====================
def parse_docx(path: Path, *, doc_id: str, deseal: bool = True, ocr_images: bool = True) -> UDM:
    from docx import Document
    from docx.oxml.ns import qn

    paths = ensure_storage()
    img_dir = paths["processed"] / doc_id
    img_dir.mkdir(parents=True, exist_ok=True)

    doc = Document(str(path))
    udm = UDM(doc_id=doc_id, name=path.name, source_type="word", status="parsing")
    page = Page(page_no=1)
    blocks: list[Block] = []
    bi = 0
    ocr_done = 0
    seal_hit = False

    # 预取所有 rId → image part，用于内嵌图片
    rel_parts = doc.part.related_parts

    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag
        if tag == qn("w:p"):
            from docx.text.paragraph import Paragraph
            para = Paragraph(child, doc)
            text = para.text.strip()
            # 内嵌图片
            blips = child.findall(".//" + qn("a:blip"))
            for blip in blips:
                rid = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
                part = rel_parts.get(rid) if rid else None
                if part is None:
                    continue
                bi += 1
                img_block, hit, did_ocr = _handle_docx_image(
                    part, img_dir, bi, deseal=deseal,
                    ocr=ocr_images and ocr_done < IMG_OCR_MAX_COUNT,
                    doc_id=doc_id,
                )
                seal_hit = seal_hit or hit
                if did_ocr:
                    ocr_done += 1
                blocks.append(img_block)
            if text:
                bi += 1
                level = _heading_level(para)
                blocks.append(Block(
                    id=f"b{bi}",
                    type="heading" if level else "paragraph",
                    text=text,
                    text_level=level,
                ))
        elif tag == qn("w:tbl"):
            from docx.table import Table
            tbl = Table(child, doc)
            bi += 1
            blocks.append(Block(id=f"b{bi}", type="table", html=_docx_table_html(tbl)))

    page.blocks = blocks
    udm.pages = [page]
    udm.markdown = _blocks_to_md(blocks)
    udm.meta["source_html"] = _blocks_to_html(blocks)
    udm.provenance.append({"stage": "parse", "engine": "python-docx(hybrid)", "images_ocr": ocr_done})
    if seal_hit:
        udm.flags = sorted(set(udm.flags + ["seal_removed_needs_human_check"]))
    return udm


def _handle_docx_image(part, img_dir: Path, idx: int, *, deseal: bool, ocr: bool, doc_id: str):
    """保存内嵌图片 →(去章)→(MinerU OCR)。返回 (Block, seal_hit, did_ocr)。"""
    from s1_seal_removal import process_image_file

    ext = Path(part.partname).suffix or ".png"
    raw = img_dir / f"img_{idx}{ext}"
    raw.write_bytes(part.blob)
    rel_root = ensure_storage()["root"]
    seal_hit = False
    use_path = raw

    if deseal:
        desealed = img_dir / f"img_{idx}_deseal{ext}"
        try:
            info = process_image_file(raw, desealed)
            seal_hit = info["seal_detected"]
            if seal_hit:
                use_path = desealed
        except Exception:  # noqa: BLE001
            pass

    block = Block(
        id=f"img{idx}",
        type="image",
        img_path=str(use_path.relative_to(rel_root)).replace("\\", "/"),
    )
    if seal_hit:
        block.flags.append("seal_removed_needs_human_check")

    did_ocr = bool(ocr and part.blob and len(part.blob) >= IMG_OCR_MIN_BYTES)
    if did_ocr:
        try:
            from mineru_client import parse_file
            from udm import build_udm_from_mineru
            extract_dir = ensure_storage()["raw"] / doc_id / f"img_{idx}"
            res = parse_file(use_path, data_id=f"{doc_id}-img{idx}", dest_dir=extract_dir)
            if res.extract_dir:
                sub = build_udm_from_mineru(res.extract_dir, doc_id=doc_id, name=f"img{idx}", source_type="image")
                ocr_text = _extract_text_only(sub)
                block.meta["ocr_engine"] = "mineru-vlm"
                if ocr_text:
                    block.text = ocr_text
                else:
                    block.meta["ocr_note"] = "图片无可识别文字（纯图形/照片）"
        except Exception as err:  # noqa: BLE001
            block.meta["ocr_error"] = str(err)[:200]
    return block, seal_hit, did_ocr


def _extract_text_only(sub: UDM) -> str:
    """从图片 MinerU 子结果中仅提取文本/表格，丢弃纯图片自引用。"""
    parts: list[str] = []
    for pg in sub.pages:
        for b in pg.blocks:
            if b.type == "table" and b.html.strip():
                parts.append(b.html.strip())
            elif b.type in ("paragraph", "heading") and b.text.strip():
                parts.append(b.text.strip())
    return "\n\n".join(parts).strip()


def _heading_level(para) -> int | None:
    try:
        name = (para.style.name or "").lower()
    except Exception:  # noqa: BLE001
        return None
    if name.startswith("heading"):
        digits = "".join(ch for ch in name if ch.isdigit())
        return int(digits) if digits else 1
    if name in ("title",):
        return 1
    return None


def _docx_table_html(tbl) -> str:
    rows_html = []
    for row in tbl.rows:
        cells = []
        for cell in row.cells:
            txt = (cell.text or "").strip().replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            cells.append(f"<td>{txt}</td>")
        rows_html.append("<tr>" + "".join(cells) + "</tr>")
    return "<table>" + "".join(rows_html) + "</table>"


# ===================== Excel =====================
def parse_xlsx(path: Path, *, doc_id: str) -> UDM:
    from openpyxl import load_workbook

    wb = load_workbook(str(path), data_only=True, read_only=False)
    udm = UDM(doc_id=doc_id, name=path.name, source_type="excel", status="parsing")
    page = Page(page_no=1)
    blocks: list[Block] = []
    bi = 0

    for ws in wb.worksheets:
        bi += 1
        blocks.append(Block(id=f"h{bi}", type="heading", text=f"工作表：{ws.title}", text_level=2))
        html = _xlsx_sheet_html(ws)
        bi += 1
        blocks.append(Block(id=f"t{bi}", type="table", html=html, meta={"sheet": ws.title}))
    wb.close()

    page.blocks = blocks
    udm.pages = [page]
    udm.markdown = _blocks_to_md(blocks)
    udm.meta["source_html"] = _blocks_to_html(blocks)
    udm.provenance.append({"stage": "parse", "engine": "openpyxl(native)", "sheets": len(udm.pages and blocks) // 2})
    return udm


def _xlsx_sheet_html(ws) -> str:
    if ws.max_row * ws.max_column > 1000000:
        raise ValueError("工作表范围超过 100 万单元格限制")
    if ws.max_row == 0 or ws.max_column == 0:
        return "<table></table>"
    # 合并单元格：记录范围，仅顶左保留值
    merged = {}
    for rng in ws.merged_cells.ranges:
        merged[(rng.min_row, rng.min_col)] = (rng.max_row - rng.min_row + 1, rng.max_col - rng.min_col + 1)
    skip = set()
    for rng in ws.merged_cells.ranges:
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if (r, c) != (rng.min_row, rng.min_col):
                    skip.add((r, c))

    rows_html = []
    for r in range(1, ws.max_row + 1):
        cells = []
        row_has = False
        for c in range(1, ws.max_column + 1):
            if (r, c) in skip:
                continue
            val = ws.cell(row=r, column=c).value
            txt = "" if val is None else str(val)
            if txt.strip():
                row_has = True
            txt = txt.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            span = merged.get((r, c))
            attr = ""
            if span:
                if span[0] > 1:
                    attr += f' rowspan="{span[0]}"'
                if span[1] > 1:
                    attr += f' colspan="{span[1]}"'
            cells.append(f"<td{attr}>{txt}</td>")
        rows_html.append("<tr>" + "".join(cells) + "</tr>")
    return "<table>" + "".join(rows_html) + "</table>"


# ===================== 共用渲染 =====================
def _blocks_to_md(blocks: list[Block]) -> str:
    parts = []
    for b in blocks:
        if b.type == "heading":
            parts.append("#" * max(1, min(6, b.text_level or 2)) + " " + b.text)
        elif b.type == "table" and b.html:
            parts.append(b.html)
        elif b.type == "image":
            line = f"![]({b.img_path})" if b.img_path else ""
            if b.text.strip():
                line += "\n\n" + b.text
            if line:
                parts.append(line)
        elif b.text.strip():
            parts.append(b.text)
    return "\n\n".join(parts)


def _blocks_to_html(blocks: list[Block]) -> str:
    parts = []
    for b in blocks:
        if b.type == "heading":
            lv = max(1, min(6, b.text_level or 2))
            parts.append(f"<h{lv}>{_esc(b.text)}</h{lv}>")
        elif b.type == "table" and b.html:
            parts.append(b.html)
        elif b.type == "image":
            if b.img_path:
                parts.append(f'<img src="{public_storage_url(b.img_path)}" style="max-width:100%" />')
            if b.text.strip():
                parts.append(f"<pre>{_esc(b.text)}</pre>")
        elif b.text.strip():
            parts.append(f"<p>{_esc(b.text)}</p>")
    return "\n".join(parts)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
