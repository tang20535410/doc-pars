#!/usr/bin/env python3
"""S4 表格错列修复（通用）：去全空列 + 标记列异常。详见 table_repair.s4_col。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))
from table_repair import s4_col as process  # noqa: E402
from udm import UDM  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s4_table_col.py <udm.json>", file=sys.stderr)
        return 2
    p = Path(sys.argv[1])
    u = UDM.load(p)
    process(u)
    u.save(p)
    print(f"S4 完成: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
