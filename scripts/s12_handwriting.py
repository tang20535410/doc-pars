"""S12 手写内容视觉补全：MinerU 常漏掉单据上的手写签名/日期/勾选/填写。
用 qwen-vl 只提取**手写**部分，作为独立块追加到页末，打标人工核对。

不改动 MinerU 已提取的印刷体内容，只补充其遗漏的手写信息（签收人、签收日期、
勾选结果☑、手填数量等）——这些往往是单据的关键签认信息，缺失会让 RAG/AI 漏判。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from config import ensure_storage  # noqa: E402
from llm_client import LLMError, qwen_vl_chat  # noqa: E402
from udm import UDM, Block  # noqa: E402

_SYS = "你是精准的单据识别器，只输出条目，不要解释。"
_PROMPT = (
    "这是一张表单/单据的扫描图。请**只提取其中手写的内容**，按「字段：值」逐条列出。\n"
    "规则：\n"
    "1) 印刷体文字一律不要输出，只输出手写部分（手写签名、手写日期、手写填写的数字/文字、"
    "手写勾选☑或打钩√的选项）；\n"
    "2) 勾选框请判断哪个被勾选，输出如「外观检测是否正常：是(已勾选)」；\n"
    "3) 手写签名尽量辨认姓名，认不出写「[手写签名，难以辨认]」；\n"
    "4) 手写日期统一按「YYYY年M月D日」；红色印章不是手写，不要当作手写内容；\n"
    "5) 若确无任何手写内容，只输出「无」。"
)


def process(udm: UDM, *, only_pages: set[int] | None = None, max_pages: int = 20) -> int:
    root = ensure_storage()["root"]
    done = 0
    attempts = 0
    for page in udm.pages:
        if attempts >= max_pages:
            break
        if only_pages and page.page_no not in only_pages:
            continue
        if not page.preview_image:
            continue
        if any(b.meta.get("s12_handwriting") for b in page.blocks):
            continue  # 已补全过
        img = (root / page.preview_image).resolve()
        if not img.is_relative_to(root.resolve()) or not img.is_file():
            continue
        attempts += 1
        try:
            out = qwen_vl_chat(_PROMPT, img, system=_SYS, temperature=0).strip()
        except LLMError as e:
            udm.meta["s12_error"] = str(e)[:160]
            continue
        if not out or out.strip() in ("无", "无。"):
            continue
        blk = Block(
            id=f"hw_{page.page_no}",
            type="paragraph",
            text="【手写内容（视觉识别，需人工核对）】\n" + out,
            flags=["ai_corrected_needs_review", "handwriting_recovered"],
            meta={"s12_handwriting": True, "ai_engine": "qwen3-vl-plus"},
        )
        page.blocks.append(blk)
        done += 1
    udm.provenance.append({"stage": "s12_handwriting", "blocks_added": done})
    return done
