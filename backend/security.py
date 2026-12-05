"""安全辅助：API 鉴权、受控静态路径、上传限制。"""

from __future__ import annotations

import hmac
from pathlib import Path

from fastapi import HTTPException, Request

from config import api_token, ensure_storage

# 允许通过 /api/assets/ 访问的子目录（相对 storage 根）
ASSET_PREFIXES = ("raw/", "processed/", "previews/")


def public_storage_url(rel: str) -> str:
    """将 storage 相对路径转为可安全暴露的 URL。"""
    p = rel.replace("\\", "/").lstrip("/")
    if p.startswith("previews/"):
        return f"/storage/previews/{p[len('previews/'):]}"
    if p.startswith("processed/"):
        return f"/storage/processed/{p[len('processed/'):]}"
    return f"/api/assets/{p}"


def resolve_asset_path(rel: str) -> Path:
    """解析 /api/assets/ 请求，禁止路径穿越。"""
    clean = rel.replace("\\", "/").lstrip("/")
    if ".." in clean.split("/"):
        raise HTTPException(400, "非法路径")
    if not any(clean.startswith(prefix) for prefix in ASSET_PREFIXES):
        raise HTTPException(403, "禁止访问该路径")
    root = ensure_storage()["root"]
    target = (root / clean).resolve()
    if not target.is_relative_to(root.resolve() / clean.split('/')[0]):
        raise HTTPException(400, "非法路径")
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    return target


def verify_api_token(request: Request) -> None:
    """若配置了 api_token，则要求请求携带 X-DocPars-Token 或 ?token=（供 img/iframe 使用）。"""
    expected = api_token()
    if not expected:
        return
    got = request.headers.get("X-DocPars-Token") or ""
    auth = request.headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        got = got or auth[7:].strip()
    if not got:
        got = request.query_params.get("token") or ""
    if not hmac.compare_digest(got.encode('utf-8'), expected.encode('utf-8')):
        raise HTTPException(401, "未授权：缺少或错误的 API Token")


def sanitize_record_for_api(record: dict) -> dict:
    """API 响应中移除内部 traceback，并标注是否作业进行中。"""
    from doc_cleanup import is_document_busy

    out = dict(record)
    out.pop("trace", None)
    doc_id = out.get("doc_id", "")
    if doc_id:
        out["busy"] = is_document_busy(doc_id, out)
    return out


def is_ai_repair_scripts(scripts: list[str] | None) -> bool:
    if not scripts:
        return False
    ai = {"s9", "s10", "s12"}
    return any(s.lower() in ai for s in scripts)
