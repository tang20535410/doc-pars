#!/usr/bin/env python3
"""对已解析的 UDM 重新运行 S8 质检并刷新索引（不调用 MinerU）。

用于调整质检规则后，批量更新历史文档的告警标记。
  python scripts/refresh_quality.py
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))

import storage  # noqa: E402
from quality import check as quality_check  # noqa: E402
from udm import UDM  # noqa: E402


def main() -> int:
    updated = 0
    from doc_cleanup import is_document_busy
    for rec in storage.list_all():
        if is_document_busy(rec["doc_id"], rec):
            continue
        udm_path = rec.get("udm_path")
        if not udm_path or not Path(udm_path).exists():
            continue
        udm = UDM.load(Path(udm_path))
        # 保留去章标记（非 S8 产生）
        seal_flag = "seal_removed_needs_human_check" in udm.flags
        quality_check(udm)
        # 汇总块级标记（含 AI 修复待审），并补回去章标记
        doc_flags = set(udm.flags)
        for page in udm.pages:
            for b in page.blocks:
                doc_flags.update(b.flags)
        if seal_flag:
            doc_flags.add("seal_removed_needs_human_check")
        udm.flags = sorted(doc_flags)
        udm.save(Path(udm_path))
        storage.upsert(rec["doc_id"], {
            "suspect_blocks": udm.meta.get("suspect_blocks", 0),
            "flags": udm.flags,
        })
        print(f"{rec['name']}: suspects={udm.meta.get('suspect_blocks')} flags={udm.flags}", flush=True)
        updated += 1
    print(f"DONE 刷新 {updated} 个文档", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
