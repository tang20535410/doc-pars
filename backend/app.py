"""文档解析模块 MVP —— FastAPI 后端。

接口：
  GET  /                       审核前端页面
  GET  /api/connectivity       MinerU 连通性/鉴权检查
  POST /api/upload             上传单个文件
  POST /api/upload/batch       批量上传
  POST /api/parse/batch        批量入队解析（默认全部「待解析」）
  GET  /api/docs               文档列表
  GET  /api/docs/{id}          文档详情（含 UDM）
  POST /api/docs/{id}/parse    触发解析（后台线程）
  POST /api/docs/{id}/review   标记为已审核
  POST /api/docs/delete         批量删除（full / parse_data）
  POST /api/docs/{id}/export   导出 Markdown/JSON 到 storage/exports
静态：
  /storage/...                 预览图、处理后产物
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import jobqueue
import storage
from config import ensure_storage, parse_workers
from doc_cleanup import delete_document
from mineru_client import check_connectivity
from pipeline import source_type_of
from result_validator import validate as validate_udm
from udm import UDM

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
PATHS = ensure_storage()


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init_db()
    jobqueue.start_workers(parse_workers())
    yield


app = FastAPI(title="文档解析模块", version="0.2.0", lifespan=lifespan)
app.mount("/storage", StaticFiles(directory=str(PATHS["root"])), name="storage")
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

ALLOWED_EXTS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
    ".docx", ".doc", ".xlsx", ".xls",
}


@app.get("/")
def index() -> FileResponse:
    idx = FRONTEND_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(500, "前端文件缺失")
    return FileResponse(str(idx))


ALLOWED_EXT_HINT = "PDF / 图片 / Word(.docx/.doc) / Excel(.xlsx/.xls)"


async def _store_upload(file: UploadFile) -> dict:
    name = file.filename or "unnamed"
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(400, f"不支持的格式 {ext}，允许: {ALLOWED_EXT_HINT}")
    doc_id = uuid.uuid4().hex[:12]
    dest = PATHS["uploads"] / f"{doc_id}{ext}"
    content = await file.read()
    dest.write_bytes(content)
    return storage.upsert(doc_id, {
        "name": name,
        "source_path": str(dest),
        "source_type": source_type_of(dest),
        "status": "uploaded",
        "size": len(content),
    })


@app.get("/api/config")
def api_config() -> dict:
    return {"parse_workers": parse_workers(), "allowed_exts": sorted(ALLOWED_EXTS)}


@app.get("/api/connectivity")
def connectivity() -> JSONResponse:
    try:
        batch_id = check_connectivity()
        return JSONResponse({"ok": True, "batch_id": batch_id})
    except Exception as err:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(err)}, status_code=502)


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)) -> dict:
    return await _store_upload(file)


@app.post("/api/upload/batch")
async def upload_batch(files: list[UploadFile] = File(...)) -> dict:
    if not files:
        raise HTTPException(400, "未收到文件")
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


@app.post("/api/parse/batch")
def parse_batch(
    doc_ids: list[str] | None = Body(default=None),
    deseal: bool = Body(default=True),
) -> dict:
    """将「待解析」文档批量入队；doc_ids 省略则入队全部 uploaded 状态。"""
    if doc_ids:
        candidates = doc_ids
    else:
        candidates = [
            d["doc_id"] for d in storage.list_all()
            if d.get("status") == "uploaded"
        ]
    jobs: list[dict] = []
    skipped: list[dict] = []
    for doc_id in candidates:
        record = storage.get(doc_id)
        if not record:
            skipped.append({"doc_id": doc_id, "reason": "not_found"})
            continue
        if record.get("status") != "uploaded":
            skipped.append({"doc_id": doc_id, "reason": record.get("status", "unknown")})
            continue
        job_id = jobqueue.enqueue_parse(doc_id, deseal=deseal)
        jobs.append({"doc_id": doc_id, "job_id": job_id})
    return {"queued": len(jobs), "jobs": jobs, "skipped": skipped}


@app.post("/api/docs/delete")
def delete_docs(
    doc_ids: list[str] = Body(...),
    mode: str = Body(...),
) -> dict:
    """批量删除。mode=full 删原件+记录；mode=parse_data 仅删解析产物并重置为待解析。"""
    if mode not in ("full", "parse_data"):
        raise HTTPException(400, "mode 必须为 full 或 parse_data")
    if not doc_ids:
        raise HTTPException(400, "doc_ids 不能为空")
    results = [delete_document(doc_id, mode=mode) for doc_id in doc_ids]
    ok = sum(1 for r in results if r.get("ok"))
    return {"mode": mode, "requested": len(doc_ids), "deleted": ok, "results": results}


@app.post("/api/docs/{doc_id}/parse")
def parse(doc_id: str, deseal: bool = True) -> dict:
    record = storage.get(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    job_id = jobqueue.enqueue_parse(doc_id, deseal=deseal)
    return {"doc_id": doc_id, "status": "queued", "job_id": job_id}


@app.post("/api/docs/{doc_id}/repair")
def repair(doc_id: str, scripts: list[str] | None = Body(default=None, embed=True)) -> dict:
    """运行问题处理脚本。scripts 省略=自动跑全部 S2–S7；可传 ['s5','s3',...]。"""
    record = storage.get(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    if not record.get("udm_path"):
        raise HTTPException(400, "文档尚未解析")
    job_id = jobqueue.enqueue_repair(doc_id, scripts=scripts)
    return {"doc_id": doc_id, "status": "queued", "job_id": job_id}


@app.post("/api/docs/{doc_id}/blocks/{block_id}/resolve")
def resolve_block(doc_id: str, block_id: str, action: str = Body(..., embed=True)) -> dict:
    """处理 AI 修复建议：action=accept 采纳；action=reject 还原原文。"""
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

    is_ai_added = ("original_html" not in target.meta
                   and "original_text" not in target.meta)
    if action == "reject":
        if "original_html" in target.meta:
            target.html = target.meta["original_html"]
        if "original_text" in target.meta:
            target.text = target.meta["original_text"]
        elif is_ai_added:
            # AI 新增块（如手写补全）无原文可还原 → 直接移除
            target_page.blocks = [b for b in target_page.blocks if b.id != block_id]
    if target in target_page.blocks:
        # accept 或 reject（保留型）后均清除待审标记与原文备份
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
        flags=udm.flags, suspect_blocks=udm.meta.get("suspect_blocks", 0),
    )
    return {"doc_id": doc_id, "block_id": block_id, "action": action, "flags": udm.flags}


@app.get("/api/jobs")
def jobs() -> list[dict]:
    return storage.list_jobs()


@app.get("/api/jobs/{job_id}")
def job(job_id: str) -> dict:
    j = storage.get_job(job_id)
    if not j:
        raise HTTPException(404, "作业不存在")
    return j


@app.get("/api/docs")
def list_docs() -> list[dict]:
    records = storage.list_all()
    out: list[dict] = []
    for rec in records:
        item = dict(rec)
        udm_path = rec.get("udm_path")
        table_count = 0
        if udm_path and Path(udm_path).exists():
            try:
                data = json.loads(Path(udm_path).read_text(encoding="utf-8"))
                for page in data.get("pages", []):
                    for block in page.get("blocks", []):
                        if block.get("type") == "table":
                            table_count += 1
            except (OSError, ValueError, KeyError):
                table_count = 0
        item["table_count"] = table_count
        out.append(item)
    return out


@app.get("/api/docs/{doc_id}")
def get_doc(doc_id: str) -> dict:
    record = storage.get(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    udm_path = record.get("udm_path")
    udm_data = None
    if udm_path and Path(udm_path).exists():
        udm_data = UDM.load(Path(udm_path))
        import dataclasses
        udm_data = dataclasses.asdict(udm_data)
    return {"record": record, "udm": udm_data}


@app.post("/api/docs/{doc_id}/review")
def review(doc_id: str) -> dict:
    record = storage.get(doc_id)
    if not record:
        raise HTTPException(404, "文档不存在")
    udm_path = record.get("udm_path")
    if udm_path and Path(udm_path).exists():
        udm = UDM.load(Path(udm_path))
        report = validate_udm(udm)
        udm.status = "reviewed"
        udm.provenance.append({"stage": "review", "action": "confirmed"})
        udm.save(Path(udm_path))
        storage.set_status(doc_id, "reviewed", validation=udm.meta.get("validation"))
        return {"status": "reviewed", "validation": report.to_dict()}
    return storage.set_status(doc_id, "reviewed")


@app.get("/api/docs/{doc_id}/validate")
def validate_doc(doc_id: str) -> dict:
    record = storage.get(doc_id)
    if not record or not record.get("udm_path"):
        raise HTTPException(404, "文档未解析")
    udm = UDM.load(Path(record["udm_path"]))
    report = validate_udm(udm)
    udm.save(Path(record["udm_path"]))
    return report.to_dict()


@app.post("/api/docs/{doc_id}/export")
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
    md_path = base / f"{Path(record['name']).stem}.md"
    json_path = base / f"{Path(record['name']).stem}.udm.json"
    md_path.write_text(udm.markdown, encoding="utf-8")
    udm.save(json_path)
    return {
        "markdown": str(md_path),
        "udm": str(json_path),
        "validation": report.to_dict(),
    }
