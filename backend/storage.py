"""文档与作业存储（SQLite）。

替代原 JSON 索引。保持原 API：upsert / get / list_all / set_status / now_iso，
新增 jobs 相关函数。首次初始化时自动从旧 storage/index.json 迁移。
"""

from __future__ import annotations

import json
from contextlib import contextmanager
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import ensure_storage

_LOCK = threading.Lock()
_INIT = False


def _db_path() -> Path:
    return ensure_storage()["root"] / "docpars.db"


@contextmanager
def _conn():
    conn = sqlite3.connect(_db_path(), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db() -> None:
    global _INIT
    with _LOCK:
        if _INIT:
            return
        with _conn() as c:
            c.execute("""
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    name TEXT, status TEXT,
                    created_at TEXT, updated_at TEXT,
                    data TEXT
                )""")
            c.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    doc_id TEXT, type TEXT, status TEXT,
                    params TEXT, error TEXT,
                    created_at TEXT, started_at TEXT, finished_at TEXT
                )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
        _INIT = True
        _migrate_from_json()


def _migrate_from_json() -> None:
    legacy = ensure_storage()["root"] / "index.json"
    if not legacy.exists():
        return
    with _conn() as c:
        n = c.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        if n:
            return
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return
        for doc_id, rec in data.items():
            c.execute(
                "INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?,?)",
                (doc_id, rec.get("name"), rec.get("status"),
                 rec.get("created_at", now_iso()), rec.get("updated_at", now_iso()),
                 json.dumps(rec, ensure_ascii=False)),
            )
    legacy.rename(legacy.with_suffix(".json.migrated"))


# ---------------- 文档 ----------------
def upsert(doc_id: str, record: dict[str, Any], *, remove_keys: tuple[str, ...] | None = None) -> dict:
    init_db()
    with _LOCK, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT data FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
        existing = json.loads(row["data"]) if row else {}
        if remove_keys:
            for k in remove_keys:
                existing.pop(k, None)
        existing.update(record)
        existing["doc_id"] = doc_id
        existing["updated_at"] = now_iso()
        existing.setdefault("created_at", existing["updated_at"])
        c.execute(
            "INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?,?)",
            (doc_id, existing.get("name"), existing.get("status"),
             existing["created_at"], existing["updated_at"],
             json.dumps(existing, ensure_ascii=False)),
        )
        return existing


def get(doc_id: str) -> dict | None:
    init_db()
    with _conn() as c:
        row = c.execute("SELECT data FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
        return json.loads(row["data"]) if row else None


def list_all() -> list[dict]:
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT data FROM documents ORDER BY created_at DESC"
        ).fetchall()
        return [json.loads(r["data"]) for r in rows]


def set_status(doc_id: str, status: str, *, remove_keys: tuple[str, ...] | None = None, **extra: Any) -> dict:
    return upsert(doc_id, {"status": status, **extra}, remove_keys=remove_keys)


def delete_document_record(doc_id: str) -> bool:
    init_db()
    with _LOCK, _conn() as c:
        cur = c.execute("DELETE FROM documents WHERE doc_id=?", (doc_id,))
        return cur.rowcount > 0


def delete_jobs_for_doc(doc_id: str) -> int:
    init_db()
    with _LOCK, _conn() as c:
        cur = c.execute("DELETE FROM jobs WHERE doc_id=?", (doc_id,))
        return cur.rowcount


# ---------------- 作业队列 ----------------
def create_job(doc_id: str, job_type: str, params: dict | None = None) -> str:
    init_db()
    job_id = uuid.uuid4().hex[:12]
    with _LOCK, _conn() as c:
        c.execute(
            "INSERT INTO jobs (job_id,doc_id,type,status,params,error,created_at,started_at,finished_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (job_id, doc_id, job_type, "queued",
             json.dumps(params or {}, ensure_ascii=False), None, now_iso(), None, None),
        )
    return job_id


_JOB_MUTABLE = frozenset({
    "status", "error", "started_at", "finished_at", "params",
})


def active_job_for_doc(doc_id: str) -> dict | None:
    """返回该文档 queued/running 的作业（若有）。"""
    init_db()
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM jobs WHERE doc_id=? AND status IN ('queued','running') "
            "ORDER BY created_at DESC LIMIT 1",
            (doc_id,),
        ).fetchone()
        return dict(row) if row else None


def update_job(job_id: str, **fields: Any) -> None:
    if not fields:
        return
    bad = set(fields) - _JOB_MUTABLE
    if bad:
        raise ValueError(f"不允许更新的作业字段: {bad}")
    cols = ", ".join(f"{k}=?" for k in fields)
    with _LOCK, _conn() as c:
        c.execute(f"UPDATE jobs SET {cols} WHERE job_id=?", (*fields.values(), job_id))


def get_job(job_id: str) -> dict | None:
    init_db()
    with _conn() as c:
        row = c.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return dict(row) if row else None


def list_jobs(limit: int = 50) -> list[dict]:
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def reset_stale_jobs() -> list[dict]:
    """重启恢复：把 running/queued 的作业重新入队。返回需重跑的作业列表。"""
    init_db()
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT * FROM jobs WHERE status IN ('queued','running')"
        ).fetchall()
        jobs = [dict(r) for r in rows]
        c.execute("UPDATE jobs SET status='queued', started_at=NULL "
                  "WHERE status IN ('queued','running')")
    return jobs
