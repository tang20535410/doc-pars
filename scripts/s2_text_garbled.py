#!/usr/bin/env python3
"""S2 文字乱码修复（通用，作用于 UDM 文本块）。

可自动修复的情形：
  - mojibake（UTF-8 被误按 latin-1/cp1252 解码），尝试 encode('latin-1').decode('utf-8')
不可自动修复的情形（OCR 误识、字体缺失）：
  - 仅检测并打标 'garbled'/'garbled_unfixed'，路由人工核对（不臆改内容）。

可单独 CLI：python scripts/s2_text_garbled.py storage/udm/<id>.json
也可被 repair.py / 队列调用：process(udm) -> udm
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))

from quality import garbled_ratio  # noqa: E402
from udm import UDM  # noqa: E402

_MOJIBAKE_HINT = ("Ã", "Â", "â€", "\ufffd", "ï¼", "ã€")


def try_fix_mojibake(text: str) -> str | None:
    """尝试修复 mojibake，仅当修复后乱码率明显下降才返回新文本。"""
    if not text or not any(h in text for h in _MOJIBAKE_HINT):
        return None
    for enc in ("latin-1", "cp1252"):
        try:
            fixed = text.encode(enc, errors="strict").decode("utf-8", errors="strict")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if garbled_ratio(fixed) + 0.05 < garbled_ratio(text):
            return fixed
    return None


def process(udm: UDM, *, garbled_thresh: float = 0.25) -> UDM:
    fixed_count = 0
    flagged = 0
    for page in udm.pages:
        for block in page.blocks:
            if block.type not in {"paragraph", "heading"} or not block.text.strip():
                continue
            gr = garbled_ratio(block.text)
            if gr < garbled_thresh:
                continue
            fixed = try_fix_mojibake(block.text)
            if fixed is not None:
                block.meta["text_before_s2"] = block.text
                block.text = fixed
                block.flags = [f for f in block.flags if f != "garbled"]
                block.flags.append("garbled_fixed_s2")
                fixed_count += 1
            else:
                if "garbled" not in block.flags:
                    block.flags.append("garbled")
                if "garbled_unfixed" not in block.flags:
                    block.flags.append("garbled_unfixed")
                flagged += 1
    udm.provenance.append({
        "stage": "repair", "script": "s2_text_garbled",
        "fixed": fixed_count, "unfixed": flagged,
    })
    return udm


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s2_text_garbled.py <udm.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    udm = UDM.load(path)
    process(udm)
    udm.save(path)
    print(f"S2 完成: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
