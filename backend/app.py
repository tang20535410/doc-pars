"""文档解析模块 —— FastAPI 后端。"""

from __future__ import annotations

import dataclasses
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import jobqueue
import storage
from config import api_token, ensure_storage, max_batch_upload_count, max_upload_bytes, parse_workers
from doc_cleanup import delete_document, is_document_busy, normalize_document_status
from jobqueue import JobBusyError
from mineru_client import check_connectivity
from pipeline import ensure_office_preview_html, ensure_previews, source_type_of
from result_validator import validate as validate_udm
from security import (
    is_ai_repair_scripts,
    public_storage_url,
    resolve_asset_path,
    sanitize_record_for_api,
    verify_api_token,
)
from udm import UDM
from udm_stats import record_fields_from_udm

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
PATHS = ensure_storage()

API_DEPS = [Depends(verify_api_token)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init_db()
    jobqueue.start_workers(parse_workers())
    yield


app = FastAPI(title="文档解析模块", version="0.3.0", lifespan=lifespan)
@app.get("/storage/{category}/{rel:path}", dependencies=API_DEPS)
def protected_storage(category: str, rel: str) -> FileResponse:
    if category not in {"previews", "processed"}:
        raise HTTPException(403, "禁止访问该路径")
    path = resolve_asset_path(f"{category}/{rel}")
    return FileResponse(str(path), headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

ALLOWED_EXTS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
    ".docx", ".doc", ".xlsx", ".xls",
}
ALLOWED_EXT_HINT = "PDF / 图片 / Word(.docx/.doc) / Excel(.xlsx/.xls)"
MAX_UPLOAD = max_upload_bytes()

_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}


def _media_type_for(path: Path) -> str | None:
    return _MEDIA_TYPES.get(path.suffix.lower())


@app.get("/")
def index() -> FileResponse:
    idx = FRONTEND_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(500, "前端文件缺失")
    return FileResponse(str(idx))


async def _store_upload(file: UploadFile) -> dict:
    name = file.filename or "unnamed"
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(400, f"不支持的格式 {ext}，允许: {ALLOWED_EXT_HINT}")
    doc_id = uuid.uuid4().hex[:12]
    dest = PATHS["uploads"] / f"{doc_id}{ext}"
    total = 0
    try:
        with dest.open("xb") as out:
            while chunk := await file.read(1 << 20):
                total += len(chunk)
                if total > MAX_UPLOAD:
                    raise HTTPException(413, f"文件超过上限 {MAX_UPLOAD // (1024 * 1024)} MB")
                out.write(chunk)
        if not total:
            raise HTTPException(400, "不允许上传空文件")
        return storage.upsert(doc_id, {
            "name": name, "source_path": str(dest),
            "source_type": source_type_of(dest),
            "status": "uploaded", "size": total,
        })
    except FileExistsError:
        raise HTTPException(409, "文件 ID 冲突，请重试")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


def _job_http(err: Exception) -> HTTPException:
    if isinstance(err, JobBusyError):
        return HTTPException(409, str(err))
    return HTTPException(400, str(err))


@app.get("/api/config")
def api_config() -> dict:
    return {
        "parse_workers": parse_workers(),
        "allowed_exts": sorted(ALLOWED_EXTS),
        "max_upload_mb": MAX_UPLOAD // (1024 * 1024),
        "auth_required": bool(api_token()),
    }


@app.get("/api/connectivity", dependencies=API_DEPS)
def connectivity(live: bool = Query(False)) -> JSONResponse:
    try:
        token = check_connectivity(live=live)
        return JSONResponse({"ok": True, "mode": "live" if live else "config", "batch_id": token})
    except Exception as err:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "连接检查失败"}, status_code=502)


@app.get("/api/assets/{rel:path}", dependencies=API_DEPS)
def serve_asset(rel: str) -> FileResponse:
    path = resolve_asset_path(rel)
    return FileResponse(
        str(path),
        media_type=_media_type_for(path),
        content_disposition_type="inline",
    )


@app.get("/api/docs/{doc_id}/original", dependencies=API_DEPS)
def serve_original(doc_id: str, download: bool = Query(False)) -> FileResponse:
    record = storage.get(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    src = Path(record.get("source_path", ""))
    if not src.is_file():
        raise HTTPException(404, "原件不存在")
    # 默认 inline，供 iframe/img 内嵌预览；download=true 时触发下载
    return FileResponse(
        str(src),
        media_type=_media_type_for(src),
        filename=record.get("name") or src.name,
        content_disposition_type="attachment" if download else "inline",
    )


@app.post("/api/upload", dependencies=API_DEPS)
async def upload(file: UploadFile = File(...)) -> dict:
    return await _store_upload(file)


@app.post("/api/upload/batch", dependencies=API_DEPS)
async def upload_batch(files: list[UploadFile] = File(...)) -> dict:
    if not files:
        raise HTTPException(400, "未收到文件")
    limit = max_batch_upload_count()
    if len(files) > limit:
        raise HTTPException(400, f"单次最多上传 {limit} 个文件")
    records: list[dict] = []
    errors: list[dict] = []
    for f in files:
        try:
            records.append(await _store_upload(f))
        except HTTPException as err:
            errors.append({"name": f.filename or "unnamed", "error": err.detail})
    if not records and errors:
        raise HTTPException(400, detail={"message": "全部上传失败", "errors": errors})
    return {"uploaded": len(records), "records": records, "errors": errors}


@app.post("/api/parse/batch", dependencies=API_DEPS)
def parse_batch(
    doc_ids: list[str] | None = Body(default=None),
    deseal: bool = Body(default=True),
) -> dict:
    candidates = doc_ids or [
        d["doc_id"] for d in storage.list_all() if d.get("status") == "uploaded"
    ]
    jobs: list[dict] = []
    skipped: list[dict] = []
    for doc_id in candidates:
        try:
            job_id = jobqueue.enqueue_parse(doc_id, deseal=deseal)
            jobs.append({"doc_id": doc_id, "job_id": job_id})
        except JobBusyError as err:
            skipped.append({"doc_id": doc_id, "reason": str(err)})
        except ValueError as err:
            skipped.append({"doc_id": doc_id, "reason": str(err)})
    return {"queued": len(jobs), "jobs": jobs, "skipped": skipped}


@app.post("/api/docs/delete", dependencies=API_DEPS)
def delete_docs(doc_ids: list[str] = Body(...), mode: str = Body(...)) -> dict:
    if mode not in ("full", "parse_data"):
        raise HTTPException(400, "mode 必须为 full 或 parse_data")
    if not doc_ids:
        raise HTTPException(400, "doc_ids 不能为空")
    results = [delete_document(doc_id, mode=mode) for doc_id in doc_ids]
    ok = sum(1 for r in results if r.get("ok"))
    return {"mode": mode, "requested": len(doc_ids), "deleted": ok, "results": results}


@app.post("/api/docs/{doc_id}/parse", dependencies=API_DEPS)
def parse(doc_id: str, deseal: bool = True) -> dict:
    try:
        job_id = jobqueue.enqueue_parse(doc_id, deseal=deseal)
    except JobBusyError as err:
        raise _job_http(err) from err
    except ValueError as err:
        raise HTTPException(404, str(err)) from err
    return {"doc_id": doc_id, "status": "queued", "job_id": job_id}


@app.post("/api/docs/{doc_id}/repair", dependencies=API_DEPS)
def repair(
    doc_id: str,
    scripts: list[str] | None = Body(default=None, embed=True),
    confirm_ai: bool = Body(default=False, embed=True),
) -> dict:
    if is_ai_repair_scripts(scripts) and not confirm_ai:
        raise HTTPException(
            400,
            "AI 修复 (s9/s10/s12) 须显式传 confirm_ai=true",
        )
    try:
        job_id = jobqueue.enqueue_repair(doc_id, scripts=scripts)
    except JobBusyError as err:
        raise _job_http(err) from err
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    return {"doc_id": doc_id, "status": "queued", "job_id": job_id}


@app.post("/api/docs/{doc_id}/blocks/{block_id}/resolve", dependencies=API_DEPS)
def resolve_block(doc_id: str, block_id: str, action: str = Body(..., embed=True)) -> dict:
    if action not in ("accept", "reject"):
        raise HTTPException(400, "action 必须为 accept 或 reject")
    record = storage.get(doc_id)
    if not record or not record.get("udm_path") or not Path(record["udm_path"]).exists():
        raise HTTPException(404, "文档未解析")

    from quality import check as quality_check
    from repair import render_markdown

    path = Path(record["udm_path"])
    udm = UDM.load(path)
    had_seal = "seal_removed_needs_human_check" in udm.flags

    target = None
    target_page = None
    for page in udm.pages:
        for b in page.blocks:
            if b.id == block_id:
                target = b
                target_page = page
                break
        if target:
            break
    if target is None:
        raise HTTPException(404, "块不存在")
    if "ai_corrected_needs_review" not in target.flags:
        raise HTTPException(400, "该块无待审 AI 修复")

    is_ai_added = ("original_html" not in target.meta and "original_text" not in target.meta)
    if action == "reject":
        if "original_html" in target.meta:
            target.html = target.meta["original_html"]
        if "original_text" in target.meta:
            target.text = target.meta["original_text"]
        elif is_ai_added:
            target_page.blocks = [b for b in target_page.blocks if b.id != block_id]
    if target in target_page.blocks:
        target.flags = [f for f in target.flags if f != "ai_corrected_needs_review"]
        target.meta.pop("original_html", None)
        target.meta.pop("original_text", None)
        target.meta["ai_resolution"] = action

    quality_check(udm)
    udm.meta["markdown_repaired"] = render_markdown(udm)
    doc_flags: set = set()
    for page in udm.pages:
        for b in page.blocks:
            doc_flags.update(b.flags)
    if had_seal:
        doc_flags.add("seal_removed_needs_human_check")
    udm.flags = sorted(doc_flags)
    udm.save(path)
    storage.set_status(
        doc_id, record.get("status", "reviewing"),
        **record_fields_from_udm(udm),
    )
    return {"doc_id": doc_id, "block_id": block_id, "action": action, "flags": udm.flags}


@app.get("/api/jobs", dependencies=API_DEPS)
def jobs() -> list[dict]:
    return storage.list_jobs()


@app.get("/api/jobs/{job_id}", dependencies=API_DEPS)
def job(job_id: str) -> dict:
    j = storage.get_job(job_id)
    if not j:
        raise HTTPException(404, "作业不存在")
    return j


@app.get("/api/docs", dependencies=API_DEPS)
def list_docs() -> list[dict]:
    out: list[dict] = []
    for rec in storage.list_all():
        rec = normalize_document_status(rec["doc_id"], rec)
        out.append(sanitize_record_for_api(rec))
    return out


@app.get("/api/docs/{doc_id}", dependencies=API_DEPS)
def get_doc(doc_id: str) -> dict:
    record = normalize_document_status(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    udm_data = None
    udm_path = record.get("udm_path")
    if udm_path and Path(udm_path).exists():
        udm_data = dataclasses.asdict(UDM.load(Path(udm_path)))
    preview_pages = None
    preview_html = None
    if record.get("status") == "uploaded":
        try:
            preview_pages = ensure_previews(doc_id)
            preview_html = ensure_office_preview_html(doc_id)
        except Exception:  # noqa: BLE001
            preview_pages = []
            preview_html = None
    return {
        "record": sanitize_record_for_api(record),
        "udm": udm_data,
        "preview_pages": preview_pages,
        "preview_html": preview_html,
    }


@app.post("/api/docs/{doc_id}/reject", dependencies=API_DEPS)
def reject_doc(doc_id: str) -> dict:
    """驳回：清除解析/修复产物，重置为待解析（保留原件）。"""
    record = normalize_document_status(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    st = record.get("status", "uploaded")
    if st == "uploaded":
        raise HTTPException(400, "文档尚未解析，无需驳回")
    if is_document_busy(doc_id, record):
        raise HTTPException(409, "文档处理中，请稍后再试")
    result = delete_document(doc_id, mode="parse_data")
    if not result.get("ok"):
        raise HTTPException(409, result.get("reason", "驳回失败"))
    return {"doc_id": doc_id, "status": "uploaded", "message": "已驳回并重置为待解析"}


@app.post("/api/docs/{doc_id}/review", dependencies=API_DEPS)
def review(doc_id: str, force: bool = Query(False)) -> dict:
    record = storage.get(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    udm_path = record.get("udm_path")
    if not udm_path or not Path(udm_path).exists():
        raise HTTPException(400, "文档尚未解析")
    udm = UDM.load(Path(udm_path))
    report = validate_udm(udm)
    udm.save(Path(udm_path))
    if not report.ok and not force:
        raise HTTPException(
            422,
            detail={
                "message": "确认已审核前校验未通过；加 ?force=true 可强制确认",
                "validation": report.to_dict(),
            },
        )
    udm.status = "reviewed"
    udm.provenance.append({"stage": "review", "action": "confirmed", "force": force})
    udm.save(Path(udm_path))
    storage.set_status(doc_id, "reviewed", validation=udm.meta.get("validation"))
    return {"status": "reviewed", "validation": report.to_dict(), "force": force}


@app.get("/api/docs/{doc_id}/validate", dependencies=API_DEPS)
def validate_doc(doc_id: str) -> dict:
    record = storage.get(doc_id)
    if not record or not record.get("udm_path"):
        raise HTTPException(404, "文档未解析")
    udm = UDM.load(Path(record["udm_path"]))
    report = validate_udm(udm)
    udm.save(Path(record["udm_path"]))
    return report.to_dict()


@app.post("/api/docs/{doc_id}/export", dependencies=API_DEPS)
def export(doc_id: str, force: bool = Query(False)) -> dict:
    record = storage.get(doc_id)
    if not record or not record.get("udm_path"):
        raise HTTPException(404, "文档未解析")
    udm = UDM.load(Path(record["udm_path"]))
    report = validate_udm(udm)
    udm.save(Path(record["udm_path"]))
    if not report.ok and not force:
        raise HTTPException(
            422,
            detail={
                "message": "导出前校验未通过，请先修复或人工审核；加 ?force=true 可强制导出",
                "validation": report.to_dict(),
            },
        )
    base = PATHS["exports"] / doc_id
    base.mkdir(parents=True, exist_ok=True)
    safe_stem = Path(record["name"]).stem[:120] or doc_id
    md_path = base / f"{safe_stem}.md"
    json_path = base / f"{safe_stem}.udm.json"
    md_path.write_text(udm.meta.get("markdown_repaired", udm.markdown), encoding="utf-8")
    udm.save(json_path)
    return {
        "markdown": str(md_path),
        "udm": str(json_path),
        "validation": report.to_dict(),
    }
