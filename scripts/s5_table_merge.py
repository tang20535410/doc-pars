#!/usr/bin/env python3
"""S5 表格错误合并修复（通用）：展开 colspan/rowspan，规整为矩形。详见 table_repair.s5_merge。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))
from table_repair import s5_merge as process  # noqa: E402
from udm import UDM  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s5_table_merge.py <udm.json>", file=sys.stderr)
        return 2
    p = Path(sys.argv[1])
    u = UDM.load(p)
    process(u)
    u.save(p)
    print(f"S5 完成: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
