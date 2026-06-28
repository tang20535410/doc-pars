#!/usr/bin/env python3
"""S7 表格乱码检测（通用）：单元格级乱码 + 列类型一致性。详见 table_repair.s7_garbled。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))
from table_repair import s7_garbled as process  # noqa: E402
from udm import UDM  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s7_table_garbled.py <udm.json>", file=sys.stderr)
        return 2
    p = Path(sys.argv[1])
    u = UDM.load(p)
    process(u)
    u.save(p)
    print(f"S7 完成: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
