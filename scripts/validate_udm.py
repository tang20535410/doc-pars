#!/usr/bin/env python3
"""对 UDM 运行导出前轻量校验。

  python scripts/validate_udm.py storage/udm/<doc_id>.json
  python scripts/validate_udm.py storage/udm/<doc_id>.json --strict   # 有 warning 也返回非零
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from result_validator import validate  # noqa: E402
from udm import UDM  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("udm_path", type=Path)
    ap.add_argument("--strict", action="store_true", help="warning 也视为失败")
    ap.add_argument("--save", action="store_true", help="写回 UDM")
    args = ap.parse_args()
    udm = UDM.load(args.udm_path)
    report = validate(udm)
    if args.save:
        udm.save(args.udm_path)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    if not report.ok:
        return 1
    if args.strict and report.warnings:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
