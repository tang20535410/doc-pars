"""Regression tests for the audit hardening branch."""
import io
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from mineru_client import MineruError, _safe_zip_extract
from udm import UDM, Page, Block
from quality import check
from result_validator import validate

def test_zip_sibling_escape(tmp_path):
    dest = tmp_path / "out"
    dest.mkdir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../outside.txt", "bad")
    with zipfile.ZipFile(buf) as z:
        with pytest.raises(MineruError):
            _safe_zip_extract(z, dest)

def test_atomic_udm_save(tmp_path):
    p = tmp_path / "doc.json"
    u = UDM(doc_id="x", name="x.pdf", source_type="pdf")
    u.save(p)
    assert UDM.load(p).doc_id == "x"
    assert list(tmp_path.iterdir()) == [p]

def test_quality_preserves_review_flags():
    u = UDM(doc_id="x", name="x.pdf", source_type="pdf", flags=["seal_removed_needs_human_check"])
    b = Block(id="a", type="table", html="<table><tr><td><img src='x'></td></tr></table>", flags=["ai_corrected_needs_review"])
    u.pages = [Page(page_no=1, blocks=[b])]
    check(u)
    check(u)
    assert b.flags.count("table_has_image_cell") == 1
    assert "ai_corrected_needs_review" in u.flags
    assert "seal_removed_needs_human_check" in u.flags
    assert not validate(u).ok

def test_pending_text_review_blocks_export_validation():
    u = UDM(doc_id="x", name="x.pdf", source_type="pdf")
    u.pages = [Page(page_no=1, blocks=[Block(id="a", type="paragraph", text="text", flags=["ai_corrected_needs_review"])])]
    assert not validate(u).ok
