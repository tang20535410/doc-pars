"""语义层客户端：DeepSeek（文本推理）+ 通义千问 VL（视觉识别）。

两者均为 OpenAI 兼容 /chat/completions 接口，统一用 requests 调用，避免引入 SDK。
- deepseek_chat: 纯文本，用于 S9 乱码/错字修复。
- qwen_vl_chat:  图文，用于 S10 表格视觉重读。

成本由调用方 gating 控制（仅对 S8 标记的可疑块调用）。
"""

from __future__ import annotations

import base64
from pathlib import Path

import requests

from config import dashscope_cfg, deepseek_cfg


class LLMError(Exception):
    pass


# 最近一次调用的 token 用量（便于成本核算；非线程安全，仅供观测）
LAST_USAGE: dict = {}


def _chat(base_url: str, api_key: str, model: str, messages: list, *, timeout: int, **kw) -> str:
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {"model": model, "messages": messages, "stream": False}
    payload.update(kw)
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as err:
        raise LLMError(f"网络错误: {err}") from err
    if resp.status_code >= 400:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
        global LAST_USAGE
        LAST_USAGE = {"model": model, **(data.get("usage") or {})}
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, ValueError) as err:
        raise LLMError(f"响应解析失败: {err}; body={resp.text[:300]}") from err


def deepseek_chat(
    user: str,
    *,
    system: str | None = None,
    model: str | None = None,
    temperature: float = 0.0,
    thinking: bool = False,
    timeout: int = 120,
) -> str:
    # 默认非思考模式：结构化清理任务无需思维链，省约 50× 输出 token（成本关键）。
    cfg = deepseek_cfg()
    messages: list = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})
    kw: dict = {"thinking": {"type": "enabled" if thinking else "disabled"}}
    if not thinking:
        kw["temperature"] = temperature  # 思考模式不支持 temperature
    return _chat(
        cfg["base_url"], cfg["api_key"], model or cfg["model"], messages,
        timeout=timeout, **kw,
    )


def qwen_vl_chat(
    text: str,
    image_path: str | Path | None = None,
    *,
    system: str | None = None,
    model: str | None = None,
    timeout: int = 180,
    **kw,
) -> str:
    cfg = dashscope_cfg()
    content: list = [{"type": "text", "text": text}]
    if image_path:
        p = Path(image_path)
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        ext = (p.suffix.lstrip(".") or "png").lower()
        if ext in ("jpg", "jpeg"):
            ext = "jpeg"
        content.append({"type": "image_url", "image_url": {"url": f"data:image/{ext};base64,{b64}"}})
    messages: list = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": content})
    return _chat(cfg["base_url"], cfg["api_key"], model or cfg["vl_model"], messages,
                 timeout=timeout, **kw)


def check_deepseek() -> tuple[bool, str]:
    try:
        out = deepseek_chat("回复一个字：好", timeout=30)
        return True, f"deepseek 可用：{out[:20]}"
    except Exception as err:  # noqa: BLE001
        return False, f"deepseek 不可用：{err}"


def check_qwen() -> tuple[bool, str]:
    try:
        out = qwen_vl_chat("回复一个字：好", timeout=30)
        return True, f"qwen-vl 可用：{out[:20]}"
    except Exception as err:  # noqa: BLE001
        return False, f"qwen-vl 不可用：{err}"
