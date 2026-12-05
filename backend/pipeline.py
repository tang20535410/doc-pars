"""解析管线（MVP：PDF / 图片通道）。

  上传文件 → 渲染源文件预览图 →(可选去章预处理)→ MinerU 精准API → UDM
  → S8 质检打标 → 状态置「待审核」

去章策略（MVP）：先对源图做去章预处理再送 MinerU，使 OCR 不受红章干扰。
保留「处理后」产物用于审核对比；被遮挡笔画无法全还原，统一标「需人工核对」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import fitz  # PyMuPDF

import storage
from config import ensure_storage
from mineru_client import parse_file
from quality import check as quality_check
from udm import UDM, build_udm_from_mineru
from udm_stats import record_fields_from_udm

# 引入 scripts 目录下的 S1
_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(_SCRIPTS))
from s1_seal_removal import process_image_file  # noqa: E402
from s11_table_structure import process as structural_repair  # noqa: E402
from text_normalize import process as normalize_text  # noqa: E402

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
PDF_EXTS = {".pdf"}
WORD_EXTS = {".docx", ".doc"}
EXCEL_EXTS = {".xlsx", ".xls"}


def source_type_of(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in PDF_EXTS:
        return "pdf"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in WORD_EXTS:
        return "word"
    if ext in EXCEL_EXTS:
        return "excel"
    return "other"


def render_previews(src: Path, out_dir: Path, *, dpi: int = 130) -> list[str]:
    """渲染源文件每页为 PNG（用于源文件预览）。返回相对 storage 根的路径列表。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    root = ensure_storage()["root"]
    rels: list[str] = []
    stype = source_type_of(src)
    if stype == "pdf":
        with fitz.open(src) as doc:
            zoom = dpi / 72
            mat = fitz.Matrix(zoom, zoom)
            for i, page in enumerate(doc):
                pix = page.get_pixmap(matrix=mat)
                dest = out_dir / f"page_{i + 1}.png"
                pix.save(str(dest))
                rels.append(str(dest.relative_to(root)).replace("\\", "/"))
    elif stype == "image":
        dest = out_dir / "page_1.png"
        from PIL import Image
        with Image.open(src) as im:
            im.convert("RGB").save(dest, format="PNG")
        rels.append(str(dest.relative_to(root)).replace("\\", "/"))
    return rels


def ensure_previews(doc_id: str) -> list[str]:
    """为已上传 PDF/图片生成或复用逐页预览图（待解析态原件预览用）。"""
    paths = ensure_storage()
    record = storage.get(doc_id)
    if not record:
        return []
    src = Path(record.get("source_path", ""))
    if not src.is_file():
        return []
    if source_type_of(src) not in ("pdf", "image"):
        return []
    out_dir = paths["previews"] / doc_id
    root = paths["root"]
    if out_dir.is_dir():
        pages = sorted(out_dir.glob("page_*.png"), key=lambda p: int(p.stem.split("_")[-1]))
        if pages:
            return [str(p.relative_to(root)).replace("\\", "/") for p in pages]
    return render_previews(src, out_dir)


def ensure_office_preview_html(doc_id: str) -> str | None:
    """为待解析 .docx/.xlsx 生成结构预览 HTML（浏览器内可读，不含 MinerU OCR）。"""
    paths = ensure_storage()
    record = storage.get(doc_id)
    if not record:
        return None
    src = Path(record.get("source_path", ""))
    if not src.is_file():
        return None
    ext = src.suffix.lower()
    if ext not in (".docx", ".xlsx"):
        return None
    cache = paths["previews"] / doc_id / "source_preview.html"
    if cache.is_file():
        return cache.read_text(encoding="utf-8")
    import office_parser

    if ext == ".docx":
        udm = office_parser.parse_docx(src, doc_id=doc_id, deseal=False, ocr_images=False)
    else:
        udm = office_parser.parse_xlsx(src, doc_id=doc_id)
    html = udm.meta.get("source_html") or ""
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(html, encoding="utf-8")
    return html


def deseal_previews(preview_rels: list[str], out_dir: Path) -> tuple[list[str], float, dict]:
    """对每页预览图去章，返回 (处理后相对路径, 最大印章占比, 汇总元信息)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    root = ensure_storage()["root"]
    rels: list[str] = []
    max_ratio = 0.0
    methods: dict[str, str] = {}
    for rel in preview_rels:
        src = root / rel
        dest = out_dir / Path(rel).name
        info = process_image_file(src, dest)
        max_ratio = max(max_ratio, info["seal_ratio"])
        methods[Path(rel).name] = info.get("method", "none")
        rels.append(str(dest.relative_to(root)).replace("\\", "/"))
    return rels, max_ratio, {"deseal_methods": methods}


def run_parse(doc_id: str, *, deseal: bool = True) -> UDM:
    """对已上传文件执行完整解析管线，按源类型分流。"""
    paths = ensure_storage()
    record = storage.get(doc_id)
    if not record:
        raise ValueError(f"未找到文档: {doc_id}")
    src = Path(record["source_path"])
    stype = source_type_of(src)
    ext = src.suffix.lower()

    storage.set_status(doc_id, "parsing")

    # ---- Word/Excel 走专用通道 ----
    if stype == "word" and ext == ".docx":
        import office_parser
        udm = office_parser.parse_docx(src, doc_id=doc_id, deseal=deseal)
        return _finalize_office(doc_id, udm, paths)
    if stype == "excel" and ext == ".xlsx":
        import office_parser
        udm = office_parser.parse_xlsx(src, doc_id=doc_id)
        return _finalize_office(doc_id, udm, paths)
    if stype in {"word", "excel", "other"}:
        # 旧格式 .doc/.xls 及其它 → MinerU 直接解析（无源预览/去章）
        return _parse_via_mineru_direct(doc_id, src, stype, paths)

    # ---- PDF / 图片 通道 ----
    return _parse_pdf_image(doc_id, src, stype, paths, deseal=deseal, record=record)


def _finalize_office(doc_id: str, udm: UDM, paths) -> UDM:
    normalize_text(udm)
    structural_repair(udm)  # S11 无损：序号表续行前向填充 + 跨页碎片拼接
    quality_check(udm)
    udm.status = "review_pending"
    udm_path = paths["udm"] / f"{doc_id}.json"
    udm.save(udm_path)
    storage.set_status(
        doc_id, "review_pending",
        udm_path=str(udm_path),
        seal_ratio=udm.meta.get("seal_ratio", 0.0),
        **record_fields_from_udm(udm),
    )
    return udm


def _parse_via_mineru_direct(doc_id: str, src: Path, stype: str, paths) -> UDM:
    extract_dir = paths["raw"] / doc_id
    result = parse_file(src, data_id=doc_id, dest_dir=extract_dir)
    udm = build_udm_from_mineru(
        result.extract_dir or extract_dir, doc_id=doc_id, name=src.name, source_type=stype,
    )
    normalize_text(udm)
    structural_repair(udm)  # S11 无损：序号表续行前向填充 + 跨页碎片拼接
    quality_check(udm)
    udm.status = "review_pending"
    udm.meta["total_pages"] = result.total_pages
    udm_path = paths["udm"] / f"{doc_id}.json"
    udm.save(udm_path)
    storage.set_status(
        doc_id, "review_pending",
        udm_path=str(udm_path),
        **record_fields_from_udm(udm),
    )
    return udm


def _parse_pdf_image(doc_id, src, stype, paths, *, deseal, record) -> UDM:
    # 1. 源文件预览
    preview_rels = render_previews(src, paths["previews"] / doc_id)

    # 2. 去章预处理（用于送解析的输入 + 审核对比）
    deseal_rels: list[str] = []
    seal_ratio = 0.0
    deseal_meta: dict = {}
    parse_input = src
    if deseal and stype in {"pdf", "image"}:
        deseal_rels, seal_ratio, deseal_meta = deseal_previews(
            preview_rels, paths["processed"] / doc_id
        )
        # 单页 PDF/图片：用去章后的页面图送 MinerU，避免印章区域 OCR 成 <img> 丢字
        if deseal and deseal_rels and stype in {"pdf", "image"}:
            if stype == "image" or len(deseal_rels) == 1:
                parse_input = paths["root"] / deseal_rels[0]

    # 3. MinerU 解析
    extract_dir = paths["raw"] / doc_id
    result = parse_file(parse_input, data_id=doc_id, dest_dir=extract_dir)

    # 4. 构建 UDM
    udm = build_udm_from_mineru(
        result.extract_dir or extract_dir,
        doc_id=doc_id,
        name=record["name"],
        source_type=stype,
    )
    # 绑定页面预览图
    for page in udm.pages:
        idx = page.page_no - 1
        if 0 <= idx < len(preview_rels):
            page.preview_image = preview_rels[idx]

    # 5. 归一化（LaTeX 伪乱码）+ 结构重组 + 质检
    normalize_text(udm)
    structural_repair(udm)  # S11 无损：序号表续行前向填充 + 跨页碎片拼接
    quality_check(udm)

    if seal_ratio > 0:
        udm.flags = sorted(set(udm.flags + ["seal_removed_needs_human_check"]))
        udm.provenance.append({
            "stage": "deseal", "script": "s1_seal_removal",
            "seal_ratio": seal_ratio, **deseal_meta,
        })

    udm.status = "review_pending"
    udm.meta.update({
        "preview_pages": preview_rels,
        "deseal_pages": deseal_rels,
        "seal_ratio": seal_ratio,
        "total_pages": result.total_pages,
        **deseal_meta,
    })

    udm_path = paths["udm"] / f"{doc_id}.json"
    udm.save(udm_path)

    storage.set_status(
        doc_id, "review_pending",
        udm_path=str(udm_path),
        seal_ratio=seal_ratio,
        **record_fields_from_udm(udm),
    )
    return udm
