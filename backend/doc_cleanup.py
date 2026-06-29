"""文档与解析产物清理。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from config import ensure_storage

import storage

PARSE_META_KEYS = (
    "udm_path", "page_count", "table_count", "suspect_blocks", "seal_ratio", "flags",
    "error", "trace", "repair_error", "repaired", "repaired_with", "validation",
)

BUSY_STATUSES = frozenset({"parsing", "queued", "reviewing"})


def is_document_busy(doc_id: str, record: dict[str, Any] | None = None) -> bool:
    """仅在实际作业进行中视为 busy；reviewing 且无活跃 job 视为可操作。"""
    rec = record if record is not None else storage.get(doc_id)
    if not rec:
        return False
    st = rec.get("status", "uploaded")
    if st in ("parsing", "queued"):
        return True
    if st == "reviewing" and storage.active_job_for_doc(doc_id):
        return True
    return False


def normalize_document_status(doc_id: str, record: dict[str, Any] | None = None) -> dict[str, Any]:
    """修复完成后误留 reviewing 的记录自动回到待审核。"""
    rec = record if record is not None else storage.get(doc_id)
    if not rec:
        return {}
    if rec.get("status") == "reviewing" and not storage.active_job_for_doc(doc_id):
        rec = storage.set_status(doc_id, "review_pending")
    return rec


def _artifact_paths(doc_id: str, record: dict[str, Any], paths: dict[str, Path]) -> list[Path]:
    out: list[Path] = [
        paths["raw"] / doc_id,
        paths["previews"] / doc_id,
        paths["processed"] / doc_id,
        paths["exports"] / doc_id,
        paths["udm"] / f"{doc_id}.json",
    ]
    udm_path = record.get("udm_path")
    if udm_path:
        out.append(Path(udm_path))
    return out


def _rm_path(p: Path) -> None:
    if not p.exists():
        return
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)


def remove_parse_artifacts(doc_id: str, record: dict[str, Any]) -> None:
    paths = ensure_storage()
    for p in _artifact_paths(doc_id, record, paths):
        _rm_path(p)


def remove_source_file(record: dict[str, Any]) -> None:
    sp = record.get("source_path")
    if sp:
        _rm_path(Path(sp))


def reset_to_uploaded(doc_id: str) -> dict:
    return storage.upsert(
        doc_id, {"status": "uploaded"}, remove_keys=PARSE_META_KEYS,
    )


def delete_document(doc_id: str, *, mode: str) -> dict:
    """mode: full=删原件+记录；parse_data=仅删解析产物并重置为待解析。"""
    if mode not in ("full", "parse_data"):
        raise ValueError(f"未知 mode: {mode}")

    record = storage.get(doc_id)
    if not record:
        return {"doc_id": doc_id, "ok": False, "reason": "not_found"}

    status = record.get("status", "uploaded")
    if is_document_busy(doc_id, record):
        return {"doc_id": doc_id, "ok": False, "reason": "busy", "status": status}

    storage.delete_jobs_for_doc(doc_id)
    remove_parse_artifacts(doc_id, record)

    if mode == "full":
        remove_source_file(record)
        storage.delete_document_record(doc_id)
        return {"doc_id": doc_id, "ok": True, "mode": "full"}

    reset_to_uploaded(doc_id)
    return {"doc_id": doc_id, "ok": True, "mode": "parse_data"}
