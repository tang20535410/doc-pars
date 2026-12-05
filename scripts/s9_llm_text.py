"""S9 文本语义修复：对乱码/错字块用 deepseek-v4-pro 修复。

原则（防幻觉）：
- 自门控：仅处理当前 garbled_ratio 仍超阈值的文本块，rule 已修好的不再调。
- 只改明显乱码/编码错误，禁止改动数字/金额/日期/名称，禁止增删内容。
- 永不覆盖原文：原文存入 meta['original_text']，修复结果打 flag 供人工核对。
- 数量上限，防成本失控。

用法：python scripts/s9_llm_text.py <udm.json>
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from llm_client import LLMError, deepseek_chat  # noqa: E402
from quality import garbled_ratio  # noqa: E402
from udm import UDM  # noqa: E402

MAX_BLOCKS = 50  # 单文档上限，控成本

_SYSTEM = (
    "你是中文文档 OCR 后处理专家。任务：修复给定文本中的乱码、错位编码、明显错字。"
    "严格规则：1) 只修复乱码与编码错误，保持原意；2) 绝对不得修改、推断或编造任何数字、"
    "金额、日期、编号、人名、公司名、专有名词；3) 不得增加或删除内容；4) 无法确定的字符原样保留；"
    "5) 只输出修复后的纯文本，不要解释、不要加引号或代码块。"
)


def process(udm: UDM, *, thresh: float = 0.25, max_blocks: int = MAX_BLOCKS) -> int:
    """就地修复 UDM 中的乱码文本块，返回修复块数。"""
    fixed = 0
    attempts = 0
    for page in udm.pages:
        for b in page.blocks:
            if attempts >= max_blocks:
                break
            if b.type not in ("paragraph", "heading"):
                continue
            if "ai_corrected_needs_review" in b.flags:
                continue
            text = b.text or ""
            if not text.strip() or garbled_ratio(text) < thresh:
                continue
            attempts += 1
            try:
                out = deepseek_chat(text, system=_SYSTEM).strip()
            except LLMError as err:
                b.meta["s9_error"] = str(err)[:200]
                continue
            if not out or out == text:
                continue
            b.meta.setdefault("original_text", text)
            b.text = out
            if "ai_corrected_needs_review" not in b.flags:
                b.flags.append("ai_corrected_needs_review")
            b.meta["ai_engine"] = "deepseek-v4-pro"
            fixed += 1

    udm.provenance.append({"stage": "s9_llm_text", "engine": "deepseek-v4-pro", "fixed": fixed})
    return fixed


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python s9_llm_text.py <udm.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    udm = UDM.load(path)
    n = process(udm)
    udm.save(path)
    print(f"S9 修复 {n} 块: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
