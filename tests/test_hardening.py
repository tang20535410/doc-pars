"""P0–P2 加固项回归测试。"""
from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))
sys.path.insert(0, str(_ROOT / "scripts"))

from mineru_client import _safe_zip_extract  # noqa: E402
from security import public_storage_url, resolve_asset_path  # noqa: E402
from udm import Block, Page, UDM  # noqa: E402
from udm_stats import record_fields_from_udm, table_count  # noqa: E402


def test_public_storage_url_previews():
    assert public_storage_url("previews/ab/page_1.png") == "/storage/previews/ab/page_1.png"


def test_public_storage_url_raw():
    assert public_storage_url("raw/x/img.png") == "/api/assets/raw/x/img.png"


def test_table_count():
    udm = UDM(doc_id="t", name="t.pdf", source_type="pdf")
    udm.pages = [Page(page_no=1, blocks=[
        Block(id="b0", type="table"),
        Block(id="b1", type="paragraph", text="x"),
    ])]
    assert table_count(udm) == 1
    extra = record_fields_from_udm(udm)
    assert extra["table_count"] == 1
    assert extra["page_count"] == 1


def test_safe_zip_extract_blocks_traversal(tmp_path: Path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", "bad")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf:
        with pytest.raises(Exception):
            _safe_zip_extract(zf, tmp_path)


def test_resolve_asset_rejects_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import config
    storage_root = tmp_path / "storage"
    (storage_root / "raw" / "d1").mkdir(parents=True)
    f = storage_root / "raw" / "d1" / "a.png"
    f.write_bytes(b"x")
    monkeypatch.setattr(config, "STORAGE_DIR", storage_root)
    monkeypatch.setattr(config, "ensure_storage", lambda: {
        "root": storage_root,
        "uploads": storage_root / "uploads",
        "previews": storage_root / "previews",
        "raw": storage_root / "raw",
        "udm": storage_root / "udm",
        "processed": storage_root / "processed",
        "exports": storage_root / "exports",
    })
    from importlib import reload
    import security as sec
    reload(sec)
    assert sec.resolve_asset_path("raw/d1/a.png") == f
    with pytest.raises(Exception):
        sec.resolve_asset_path("docpars.db")
