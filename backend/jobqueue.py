"""进程内任务队列：线程池 worker 消费 parse / repair 作业。

选型说明：MVP 采用「SQLite 持久化作业表 + 进程内线程池」，避免引入 Redis/Celery
外部依赖（Windows 单机友好）。作业状态落库，重启可恢复（reset_stale_jobs）。
如需多机/高并发，可平滑替换为 Celery+Redis（job 表语义保持一致）。
"""

from __future__ import annotations

import queue
import sys
import threading
import traceback
from pathlib import Path

import storage

_Q: "queue.Queue[str]" = queue.Queue()
_STARTED = False
_LOCK = threading.Lock()

# 引入 scripts 目录（repair.py 等）
_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(_SCRIPTS))


def enqueue_parse(doc_id: str, *, deseal: bool = True) -> str:
    job_id = storage.create_job(doc_id, "parse", {"deseal": deseal})
    storage.set_status(doc_id, "queued")
    _Q.put(job_id)
    return job_id


def enqueue_repair(doc_id: str, *, scripts: list[str] | None = None) -> str:
    job_id = storage.create_job(doc_id, "repair", {"scripts": scripts})
    _Q.put(job_id)
    return job_id


def _run_parse(doc_id: str, params: dict) -> None:
    from pipeline import run_parse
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
    udm.status = "reviewing"
    udm.save(path)
    storage.set_status(
        doc_id, "reviewing",
        flags=udm.flags,
        suspect_blocks=udm.meta.get("suspect_blocks", 0),
        repaired=True,
        repaired_with=udm.meta.get("repaired_with", []),
    )


def _worker(idx: int) -> None:
    while True:
        job_id = _Q.get()
        try:
            job = storage.get_job(job_id)
            if not job:
                continue
            storage.update_job(job_id, status="running", started_at=storage.now_iso())
            import json
            params = json.loads(job.get("params") or "{}")
            doc_id = job["doc_id"]
            if job["type"] == "parse":
                _run_parse(doc_id, params)
            elif job["type"] == "repair":
                _run_repair(doc_id, params)
            storage.update_job(job_id, status="done", finished_at=storage.now_iso())
        except Exception as err:  # noqa: BLE001
            storage.update_job(
                job_id, status="failed", error=str(err),
                finished_at=storage.now_iso(),
            )
            job = storage.get_job(job_id)
            if job:
                storage.set_status(job["doc_id"], "failed",
                                   error=str(err), trace=traceback.format_exc())
        finally:
            _Q.task_done()


def start_workers(n: int = 3) -> None:
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
        # 重启恢复：把未完成作业重新入队
        for job in storage.reset_stale_jobs():
            _Q.put(job["job_id"])
        for i in range(n):
            threading.Thread(target=_worker, args=(i,), daemon=True).start()
