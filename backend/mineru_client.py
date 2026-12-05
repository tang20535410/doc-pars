"""MinerU 精准解析 API (v4) 客户端。

流程（本地文件上传场景）[来源：MinerU 官方接口文档 mineru.net/apiManage/docs，实时确认]：
  1. POST /file-urls/batch  申请上传链接 → 返回 batch_id + file_urls
  2. PUT 文件字节到 file_urls[i]（不要设置 Content-Type）
  3. GET /extract-results/batch/{batch_id} 轮询 → 每个文件 state/full_zip_url
  4. 下载 full_zip_url 解压，得到 full.md / *_content_list.json / layout.json / images

注意：免费额度每账号每日 1000 页最高优先级；单文件 ≤200MB / ≤200 页。
"""

from __future__ import annotations

import tempfile
import stat
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import requests

from config import mineru_api_base, mineru_model_version, mineru_token


class MineruError(RuntimeError):
    pass


@dataclass
class ParseResult:
    state: str
    full_zip_url: str | None = None
    err_msg: str = ""
    extracted_pages: int = 0
    total_pages: int = 0
    extract_dir: Path | None = None
    raw_progress: dict = field(default_factory=dict)


def _headers() -> dict:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {mineru_token()}",
        "Accept": "*/*",
    }


def request_upload(
    file_name: str,
    data_id: str,
    *,
    is_ocr: bool = True,
    enable_table: bool = True,
    enable_formula: bool = True,
    model_version: str | None = None,
) -> tuple[str, str]:
    """申请单文件上传链接，返回 (batch_id, upload_url)。"""
    payload = {
        "enable_formula": enable_formula,
        "enable_table": enable_table,
        "model_version": model_version or mineru_model_version(),
        "files": [{"name": file_name, "data_id": data_id, "is_ocr": is_ocr}],
    }
    resp = requests.post(
        f"{mineru_api_base()}/file-urls/batch",
        headers=_headers(),
        json=payload,
        timeout=60,
    )
    resp.raise_for_status()
    body = resp.json()
    if body.get("code") not in (0, "0"):
        raise MineruError(f"申请上传链接失败: code={body.get('code')} msg={body.get('msg')}")
    data = body["data"]
    urls = data.get("file_urls") or []
    if not urls:
        raise MineruError(f"未返回上传链接: {body}")
    return data["batch_id"], urls[0]


def upload_file(upload_url: str, file_path: Path) -> None:
    """PUT 上传文件字节。MinerU 要求不设置 Content-Type。"""
    with open(file_path, "rb") as f:
        resp = requests.put(upload_url, data=f, timeout=600)
    if resp.status_code != 200:
        raise MineruError(f"文件上传失败: HTTP {resp.status_code} {resp.text[:200]}")


def poll_batch(batch_id: str, *, timeout: int = 600, interval: int = 4) -> ParseResult:
    """轮询单文件 batch 结果，返回第一条 extract_result。"""
    url = f"{mineru_api_base()}/extract-results/batch/{batch_id}"
    deadline = time.time() + timeout
    last = ParseResult(state="pending")
    while time.time() < deadline:
        resp = requests.get(url, headers=_headers(), timeout=60)
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") not in (0, "0"):
            raise MineruError(f"查询失败: code={body.get('code')} msg={body.get('msg')}")
        results = (body.get("data") or {}).get("extract_result") or []
        if results:
            item = results[0]
            progress = item.get("extract_progress") or {}
            last = ParseResult(
                state=item.get("state", "pending"),
                full_zip_url=item.get("full_zip_url"),
                err_msg=item.get("err_msg", ""),
                extracted_pages=progress.get("extracted_pages", 0),
                total_pages=progress.get("total_pages", 0),
                raw_progress=progress,
            )
            if last.state == "done":
                return last
            if last.state == "failed":
                raise MineruError(f"MinerU 解析失败: {last.err_msg}")
        time.sleep(interval)
    raise MineruError(f"轮询超时（{timeout}s），batch_id={batch_id}，最后状态={last.state}")


def _safe_zip_extract(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    root = dest_dir.resolve()
    members = zf.infolist()
    if len(members) > 20000 or sum(m.file_size for m in members) > 1024**3:
        raise MineruError("ZIP 解压容量或文件数量超过限制")
    for member in members:
        name = member.filename.replace("\\", "/")
        target = (root / name).resolve()
        if (name.startswith("/") or ":" in name or ".." in name.split("/")
                or not target.is_relative_to(root)
                or stat.S_ISLNK(member.external_attr >> 16)):
            raise MineruError(f"zip 路径非法: {member.filename}")
    zf.extractall(dest_dir)


def download_and_extract(
    zip_url: str, dest_dir: Path, *, retries: int = 5, backoff: float = 2.0
) -> Path:
    """下载结果 zip 并解压到 dest_dir，返回解压目录。

    CDN(cdn-mineru.openxlab.org.cn) 偶发 SSL EOF / 连接重置，加入流式下载 + 重试。
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    headers = {"User-Agent": "doc-pars/0.1 (+mineru-client)"}
    # 结果 CDN(cdn-mineru.openxlab.org.cn) 经本地代理(如 Clash)会 TLS 握手失败，
    # 实测必须直连。用 trust_env=False 的 Session 忽略 HTTP(S)_PROXY 环境变量。
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    for attempt in range(1, retries + 1):
        try:
            with tempfile.TemporaryFile() as buf, session.get(
                zip_url, timeout=(30, 600), stream=True, headers=headers
            ) as resp:
                resp.raise_for_status()
                total = 0
                for chunk in resp.iter_content(chunk_size=1 << 16):
                    if chunk:
                        total += len(chunk)
                        if total > 512 * 1024**2:
                            raise MineruError('ZIP 下载超过 512 MiB 限制')
                        buf.write(chunk)
                buf.seek(0)
                with zipfile.ZipFile(buf) as zf:
                    _safe_zip_extract(zf, dest_dir)
            return dest_dir
        except (requests.exceptions.RequestException, zipfile.BadZipFile) as err:
            last_err = err
            if attempt < retries:
                time.sleep(backoff * attempt)
    raise MineruError(f"下载结果 zip 失败（重试 {retries} 次）: {last_err}")


def parse_file(
    file_path: Path,
    data_id: str,
    dest_dir: Path,
    *,
    is_ocr: bool = True,
    model_version: str | None = None,
    timeout: int = 600,
) -> ParseResult:
    """端到端解析单个文件：申请→上传→轮询→下载解压。"""
    batch_id, upload_url = request_upload(
        file_path.name, data_id, is_ocr=is_ocr, model_version=model_version
    )
    upload_file(upload_url, file_path)
    result = poll_batch(batch_id, timeout=timeout)
    if result.full_zip_url:
        result.extract_dir = download_and_extract(result.full_zip_url, dest_dir)
    return result


def check_connectivity(*, live: bool = False) -> str:
    """鉴权检查。live=False 时仅验证本地 Token 配置，不调用 MinerU API。"""
    mineru_token()
    if not live:
        return "config-ok"
    batch_id, _ = request_upload("connectivity_check.pdf", "conn-check")
    return batch_id
