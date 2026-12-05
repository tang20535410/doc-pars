"""作业入队与 worker 执行。"""

from __future__ import annotations

import json
import queue
import sys
import threading
import traceback
from pathlib import Path

import storage
from config import parse_workers
from doc_cleanup import BUSY_STATUSES

_Q: "queue.Queue[str]" = queue.Queue()
_STARTED = False
_LOCK = threading.Lock()
_ENQUEUE_LOCK = threading.Lock()

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(_SCRIPTS))


class JobBusyError(ValueError):
    pass


def _assert_can_enqueue(doc_id: str, job_type: str) -> dict:
    record = storage.get(doc_id)
    if not record:
        raise ValueError(f"未找到文档: {doc_id}")
    if storage.active_job_for_doc(doc_id):
        raise JobBusyError(f"文档 {doc_id} 已有进行中的作业")
    status = record.get("status", "")
    if job_type == "parse":
        if status not in ("uploaded", "failed"):
            raise JobBusyError(f"文档状态为 {status}，无法入队解析")
    elif job_type == "repair":
        if status not in ("review_pending", "reviewing", "reviewed"):
            raise JobBusyError(f"文档状态为 {status}，无法入队修复")
        if status in BUSY_STATUSES and status != "reviewing":
            raise JobBusyError(f"文档处理中（{status}）")
    return record


def enqueue_parse(doc_id: str, *, deseal: bool = True) -> str:
    with _ENQUEUE_LOCK:
        _assert_can_enqueue(doc_id, "parse")
        job_id = storage.create_job(doc_id, "parse", {"deseal": deseal})
        storage.set_status(doc_id, "queued", repaired=False, remove_keys=("error", "trace", "repair_error"))
        _Q.put(job_id)
        return job_id


def enqueue_repair(doc_id: str, *, scripts: list[str] | None = None) -> str:
    with _ENQUEUE_LOCK:
        record = _assert_can_enqueue(doc_id, "repair")
        if not record.get("udm_path"):
            raise ValueError("文档尚未解析，无法修复")
        prior_status = record.get("status", "review_pending")
        job_id = storage.create_job(
            doc_id, "repair", {"scripts": scripts, "prior_status": prior_status},
        )
        storage.set_status(
            doc_id, "reviewing",
            repaired=False,
            repair_error=None,
            remove_keys=("error", "trace"),
        )
        _Q.put(job_id)
        return job_id


def _run_parse(doc_id: str, params: dict) -> None:
    from pipeline import run_parse
    storage.set_status(doc_id, "parsing")
    run_parse(doc_id, deseal=params.get("deseal", True))


def _run_repair(doc_id: str, params: dict) -> None:
    from repair import run_repairs
    from udm import UDM
    rec = storage.get(doc_id)
    if not rec or not rec.get("udm_path"):
        raise ValueError("文档尚未解析，无法修复")
    path = Path(rec["udm_path"])
    udm = UDM.load(path)
    udm.status = "reviewing"
    run_repairs(udm, params.get("scripts"))
    udm.status = "review_pending"
    udm.save(path)
    from udm_stats import record_fields_from_udm
    storage.set_status(
        doc_id, "review_pending",
        repaired=True,
        repaired_with=udm.meta.get("repaired_with", []),
        **record_fields_from_udm(udm),
    )


def _worker(idx: int) -> None:
    while True:
        job_id = _Q.get()
        try:
            job = storage.get_job(job_id)
            if not job:
                continue
            storage.update_job(job_id, status="running", started_at=storage.now_iso())
            params = json.loads(job.get("params") or "{}")
            doc_id = job["doc_id"]
            job_type = job["type"]
            if job_type == "parse":
                _run_parse(doc_id, params)
            elif job_type == "repair":
                _run_repair(doc_id, params)
            else:
                raise ValueError(f"未知作业类型: {job_type}")
            storage.update_job(job_id, status="done", finished_at=storage.now_iso(), error=None)
        except Exception as err:  # noqa: BLE001
            storage.update_job(
                job_id, status="failed", error=str(err),
                finished_at=storage.now_iso(),
            )
            job = storage.get_job(job_id)
            if job:
                doc_id = job["doc_id"]
                if job["type"] == "parse":
                    storage.set_status(
                        doc_id, "failed",
                        error=str(err), trace=traceback.format_exc(),
                    )
                else:
                    params = json.loads(job.get("params") or "{}")
                    prior = params.get("prior_status", "review_pending")
                    storage.set_status(
                        doc_id, prior,
                        repair_error=str(err),
                    )
        finally:
            _Q.task_done()


def start_workers(n: int | None = None) -> None:
    global _STARTED
    workers = n if n is not None else parse_workers()
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
        for job in storage.reset_stale_jobs():
            _Q.put(job["job_id"])
        for i in range(workers):
            threading.Thread(target=_worker, args=(i,), daemon=True).start()
