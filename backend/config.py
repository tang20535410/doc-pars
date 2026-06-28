"""配置加载：密钥仅从 settings.local.json 或环境变量读取（遵循工作区规则）。"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SETTINGS_FILE = PROJECT_ROOT / "settings.local.json"
STORAGE_DIR = PROJECT_ROOT / "storage"


@lru_cache(maxsize=1)
def _raw_settings() -> dict:
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            raise RuntimeError(f"settings.local.json 解析失败: {err}") from err
    return {}


def mineru_token() -> str:
    token = os.environ.get("MINERU_API_TOKEN")
    if token:
        return token.strip()
    token = _raw_settings().get("mineru", {}).get("api_token", "")
    if not token:
        raise RuntimeError(
            "未配置 MinerU Token。请在 settings.local.json 的 mineru.api_token "
            "或环境变量 MINERU_API_TOKEN 中设置。"
        )
    return token.strip()


def mineru_api_base() -> str:
    return (
        os.environ.get("MINERU_API_BASE")
        or _raw_settings().get("mineru", {}).get("api_base")
        or "https://mineru.net/api/v4"
    ).rstrip("/")


def mineru_model_version() -> str:
    return (
        os.environ.get("MINERU_MODEL_VERSION")
        or _raw_settings().get("mineru", {}).get("model_version")
        or "vlm"
    )


def deepseek_cfg() -> dict[str, str]:
    """DeepSeek（文本推理层）配置。密钥仅来自 settings.local.json 或环境变量。"""
    s = _raw_settings().get("deepseek", {})
    key = os.environ.get("DEEPSEEK_API_KEY") or s.get("api_key", "")
    if not key:
        raise RuntimeError(
            "未配置 DeepSeek Key。请在 settings.local.json 的 deepseek.api_key "
            "或环境变量 DEEPSEEK_API_KEY 中设置。"
        )
    return {
        "api_key": key.strip(),
        "base_url": (os.environ.get("DEEPSEEK_API_BASE") or s.get("api_base") or "https://api.deepseek.com").rstrip("/"),
        "model": os.environ.get("DEEPSEEK_MODEL") or s.get("model") or "deepseek-v4-pro",
    }


def dashscope_cfg() -> dict[str, str]:
    """DashScope/通义千问（视觉识别层）配置。"""
    s = _raw_settings().get("dashscope", {})
    key = os.environ.get("DASHSCOPE_API_KEY") or s.get("api_key", "")
    if not key:
        raise RuntimeError(
            "未配置 DashScope Key。请在 settings.local.json 的 dashscope.api_key "
            "或环境变量 DASHSCOPE_API_KEY 中设置。"
        )
    return {
        "api_key": key.strip(),
        "base_url": (os.environ.get("DASHSCOPE_API_BASE") or s.get("api_base") or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/"),
        "vl_model": os.environ.get("DASHSCOPE_VL_MODEL") or s.get("vl_model") or "qwen3-vl-plus",
    }


def parse_workers() -> int:
    """解析 worker 并行数（Web 任务队列 / CLI 批处理默认值）。"""
    raw = os.environ.get("DOCPARS_PARSE_WORKERS") or _raw_settings().get("parse_workers")
    try:
        n = int(raw) if raw is not None else 5
    except (TypeError, ValueError):
        n = 5
    return max(1, min(n, 16))


def ensure_storage() -> dict[str, Path]:
    """创建并返回运行时存储子目录。"""
    layout = {
        "root": STORAGE_DIR,
        "uploads": STORAGE_DIR / "uploads",      # 原件（只读语义）
        "previews": STORAGE_DIR / "previews",    # 源文件渲染的页面图片
        "raw": STORAGE_DIR / "raw",              # MinerU 原始 zip 解压结果
        "udm": STORAGE_DIR / "udm",              # 统一文档模型 JSON
        "processed": STORAGE_DIR / "processed",  # 去章等处理后产物
        "exports": STORAGE_DIR / "exports",      # 导出 MD/JSON
    }
    for path in layout.values():
        path.mkdir(parents=True, exist_ok=True)
    return layout
