"""LaTeX 伪乱码归一化（确定性、安全、不臆造）。

MinerU 常把上标单位、百分比、特殊符号输出成 LaTeX 行内公式，人工看来像乱码：
  $m^{2}$        → m²
  $m^{3}$        → m³
  $10\\%$        → 10%
  $0.05\\%$      → 0.05%
  $\\varphi 22*1.2$ → φ22*1.2
  $\\underline{/}$  → /
  $x^{2}$        → x²（通用上标）

仅做**已知模式**的等价替换；无法识别的 $...$ 一律保留原样（不猜测、不删除）。
作用于文本块与表格单元格文本（HTML 内 $...$ 只出现在可见文本中，不在标签属性里）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))

from udm import UDM  # noqa: E402

_SUP = {"0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
        "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹"}

_PCT = re.compile(r"\$\s*([\d.]+)\s*\\%\s*\$")
_VARPHI = re.compile(r"\$\s*\\varphi\s*([^$]*?)\s*\$")
_UNDERLINE = re.compile(r"\$\s*\\underline\s*\{([^}]*)\}\s*\$")
_SUPER = re.compile(r"\$\s*([A-Za-z0-9.]+)\^\{?([0-9]+)\}?\s*\$")


def _sup_repl(m: re.Match) -> str:
    base, exp = m.group(1), m.group(2)
    return base + "".join(_SUP.get(ch, "^" + ch) for ch in exp)


def normalize_latex(s: str) -> str:
    if not s or "$" not in s:
        return s
    s = _PCT.sub(r"\1%", s)
    s = _VARPHI.sub(lambda m: "φ" + m.group(1).strip(), s)
    s = _UNDERLINE.sub(r"\1", s)
    s = _SUPER.sub(_sup_repl, s)
    return s


def process(udm: UDM) -> UDM:
    n = 0
    for page in udm.pages:
        for b in page.blocks:
            if b.text and "$" in b.text:
                new = normalize_latex(b.text)
                if new != b.text:
                    b.meta.setdefault("text_before_latex", b.text)
                    b.text = new
                    n += 1
            if b.html and "$" in b.html:
                new = normalize_latex(b.html)
                if new != b.html:
                    b.meta.setdefault("html_before_latex", b.html)
                    b.html = new
                    n += 1
    udm.provenance.append({"stage": "normalize", "script": "latex", "blocks_changed": n})
    return udm


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python text_normalize.py <udm.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    udm = UDM.load(path)
    process(udm)
    udm.save(path)
    print(f"LaTeX 归一化完成: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
