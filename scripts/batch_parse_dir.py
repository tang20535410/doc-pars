#!/usr/bin/env python3
"""批量解析一个目录下的 PDF/图片/Office 样本（走完整管线）。

用法：
  python scripts/batch_parse_dir.py "G:\\ClaudeCode\\user data\\doc-pars\\tmp"
  python scripts/batch_parse_dir.py <dir> --no-deseal
  python scripts/batch_parse_dir.py <dir> --force
  python scripts/batch_parse_dir.py <dir> --workers 5   # 并行（默认 5）
  python scripts/batch_parse_dir.py <dir> --workers 1   # 串行
"""

from __future__ import annotations

import argparse
import shutil
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

import config  # noqa: E402
import storage  # noqa: E402
from pipeline import run_parse, source_type_of  # noqa: E402

EXTS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
    ".docx", ".doc", ".xlsx", ".xls",
}


def _register_file(src: Path, paths) -> str:
    doc_id = uuid.uuid4().hex[:12]
    dest = paths["uploads"] / f"{doc_id}{src.suffix.lower()}"
    if not 0 < src.stat().st_size <= config.max_upload_bytes():
        raise ValueError(f"文件为空或超过上传上限: {src.name}")
    shutil.copyfile(src, dest)
    storage.upsert(doc_id, {
        "name": src.name,
        "source_path": str(dest),
        "source_type": source_type_of(dest),
        "status": "uploaded",
        "size": dest.stat().st_size,
    })
    return doc_id


def _parse_one(doc_id: str, name: str, *, deseal: bool) -> tuple[bool, str, str]:
    try:
        udm = run_parse(doc_id, deseal=deseal)
        ratio = udm.meta.get("seal_ratio", 0.0)
        msg = (
            f"{len(udm.pages)}p seal={ratio:.4f} "
            f"suspects={udm.meta.get('suspect_blocks')} flags={udm.flags}"
        )
        return True, name, msg
    except Exception as err:  # noqa: BLE001
        storage.set_status(doc_id, "failed", error=str(err))
        return False, name, repr(err)[:160]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("directory", type=Path)
    ap.add_argument("--no-deseal", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument(
        "--workers", type=int, default=None,
        help=f"并行解析数（默认 {config.parse_workers()}，1=串行）",
    )
    args = ap.parse_args()

    workers = args.workers if args.workers is not None else config.parse_workers()
    workers = max(1, min(workers, 16))
    deseal = not args.no_deseal

    paths = config.ensure_storage()
    storage.init_db()
    done = {
        r["name"]
        for r in storage.list_all()
        if r.get("status") == "review_pending"
    }
    files = [
        p for p in sorted(args.directory.iterdir())
        if p.is_file() and p.suffix.lower() in EXTS and (args.force or p.name not in done)
    ]
    print(
        f"待解析 {len(files)} 个（跳过已解析 {len(done)} 个），workers={workers}",
        flush=True,
    )

    tasks: list[tuple[str, str]] = []
    registration_failures = 0
    for src in files:
        try:
            doc_id = _register_file(src, paths)
            tasks.append((doc_id, src.name))
        except (OSError, ValueError) as err:
            registration_failures += 1
            print(f"FAIL {src.name}: {err}", flush=True)

    ok, fail = 0, registration_failures
    if workers == 1:
        for doc_id, name in tasks:
            success, _, msg = _parse_one(doc_id, name, deseal=deseal)
            if success:
                print(f"OK   {name}: {msg}", flush=True)
                ok += 1
            else:
                print(f"FAIL {name}: {msg}", flush=True)
                fail += 1
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_parse_one, doc_id, name, deseal=deseal): name
                for doc_id, name in tasks
            }
            for fut in as_completed(futures):
                success, name, msg = fut.result()
                if success:
                    print(f"OK   {name}: {msg}", flush=True)
                    ok += 1
                else:
                    print(f"FAIL {name}: {msg}", flush=True)
                    fail += 1

    print(f"DONE 成功 {ok} 失败 {fail}", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
