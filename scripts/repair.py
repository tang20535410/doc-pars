"""修复编排器：按名/自动对 UDM 运行 S2–S7，重跑质检，生成「处理后」Markdown。

供队列 worker 和 CLI 调用。
  python scripts/repair.py <udm.json>            # 自动跑全部
  python scripts/repair.py <udm.json> s5 s3 s2   # 只跑指定脚本
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from quality import check as quality_check  # noqa: E402
from s2_text_garbled import process as s2_process  # noqa: E402
from table_repair import TABLE_REPAIRS  # noqa: E402
from udm import UDM  # noqa: E402

# 规范执行顺序：先规则类（展开合并→行→列→丢失→乱码→文本），再 AI 语义层（视觉表→文本）
# AI 阶段(s9/s10)按 token 计费，默认不自动跑，仅在显式请求时执行（opt-in 控成本）。
RULE_ORDER = ["s11", "s5", "s3", "s4", "s6", "s7", "s2"]
AI_ORDER = ["s10", "s12", "s9"]
ORDER = RULE_ORDER + AI_ORDER
# scripts=None 默认跑「安全/检测/结构重组」类：
#   s11 序号表续行合并+跨页碎片拼接（保留原文）、s3/s4 仅对错列表非复制重排、
#   s6/s7 仅打标、s2 仅修真乱码。s5（展开合并）opt-in。
DEFAULT_AUTO = {"s11", "s3", "s4", "s6", "s7", "s2"}
ALL = set(ORDER)


def render_markdown(udm: UDM) -> str:
    """从 UDM 块渲染「处理后」Markdown（表格保留 HTML，marked 可渲染）。"""
    parts: list[str] = []
    for page in udm.pages:
        for b in page.blocks:
            if b.type == "heading":
                level = b.text_level or 2
                parts.append("#" * max(1, min(6, level)) + " " + b.text)
            elif b.type == "table" and b.html:
                parts.append(b.html)
            elif b.type == "image" and b.img_path:
                parts.append(f"![]({b.img_path})")
            elif b.type == "equation":
                parts.append(b.text)
            elif b.text.strip():
                parts.append(b.text)
    return "\n\n".join(parts)


def run_repairs(udm: UDM, scripts: list[str] | None = None) -> UDM:
    # 默认(scripts=None)只跑规则类；AI 阶段必须显式请求（如 ["s10","s9"]）
    requested = DEFAULT_AUTO if not scripts else {s.lower() for s in scripts}
    had_seal = "seal_removed_needs_human_check" in udm.flags
    applied: list[str] = []
    for name in ORDER:
        if name not in requested:
            continue
        if name == "s2":
            s2_process(udm)
        elif name == "s11":
            from s11_table_structure import process as s11_process
            s11_process(udm)
        elif name == "s9":
            from s9_llm_text import process as s9_process
            s9_process(udm)
        elif name == "s10":
            from s10_vlm_table import process as s10_process
            s10_process(udm)
        elif name == "s12":
            from s12_handwriting import process as s12_process
            s12_process(udm)
        else:
            TABLE_REPAIRS[name](udm)
        applied.append(name)

    quality_check(udm)  # 修复后刷新质检标记
    udm.meta["markdown_repaired"] = render_markdown(udm)
    udm.meta["repaired_with"] = applied

    # 文档级汇总修复后告警
    doc_flags = set()
    for page in udm.pages:
        for b in page.blocks:
            doc_flags.update(b.flags)
    # 保留去章标记（quality_check 已覆写 udm.flags，故用修复前捕获的 had_seal）
    if had_seal:
        doc_flags.add("seal_removed_needs_human_check")
    udm.flags = sorted(doc_flags)
    udm.provenance.append({"stage": "repair_done", "applied": applied})
    return udm


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python repair.py <udm.json> [s2 s3 s4 s5 s6 s7]", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    scripts = sys.argv[2:] or None
    udm = UDM.load(path)
    run_repairs(udm, scripts)
    udm.save(path)
    print(f"修复完成: {path} applied={udm.meta.get('repaired_with')} flags={udm.flags}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
