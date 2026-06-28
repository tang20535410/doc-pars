#!/usr/bin/env python3
"""S6 表格内容丢失检测（通用）：检测内部空洞单元格并打标。详见 table_repair.s6_missing。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))
from table_repair import s6_missing as process  # noqa: E402
from udm import UDM  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s6_table_missing.py <udm.json>", file=sys.stderr)
        return 2
    p = Path(sys.argv[1])
    u = UDM.load(p)
    process(u)
    u.save(p)
    print(f"S6 完成: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
