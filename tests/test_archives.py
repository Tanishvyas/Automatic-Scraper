"""Unpacking .rar/.7z/.zip files that tenders ship inside their bundle.

The sample RAR files come from the rarfile project's test suite (ISC license).
"""

import functools
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
import zipfile

import pytest

from tender_scraper import downloads, file_server

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
RAR5 = os.path.join(FIXTURES, "sample_rar5.rar")
RAR4_SOLID = os.path.join(FIXTURES, "sample_rar4_solid.rar")
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"

HAS_BSDTAR = bool(shutil.which("bsdtar") or os.path.exists("/usr/bin/bsdtar"))
HAS_ANY_TOOL = HAS_BSDTAR or any(shutil.which(t) for t in ("unar", "7z", "7zz", "unrar"))


def _only_tool(monkeypatch, name):
    """Pretend only one extraction tool is installed."""
    real_which = shutil.which
    monkeypatch.setattr(downloads.shutil, "which",
                        lambda cmd: real_which(cmd) if cmd == name else None)
    monkeypatch.setattr(downloads.os.path, "exists",
                        lambda p, _e=os.path.exists: False if p == "/usr/bin/bsdtar" and name != "bsdtar" else _e(p))


def _tender_with_rar(tmp_path, rar_path):
    tender = tmp_path / "Org" / "2026_X_1"
    tender.mkdir(parents=True)
    with zipfile.ZipFile(tender / "2026_X_1.zip", "w") as bundle:
        bundle.writestr("RFP.pdf", PDF)
        bundle.write(rar_path, "PriceBid.rar")
    return tender


@pytest.mark.skipif(not HAS_ANY_TOOL, reason="no RAR tool installed")
def test_bundle_extraction_unpacks_nested_rar(tmp_path):
    tender = _tender_with_rar(tmp_path, RAR5)
    docs = downloads.extract_zip_to_docs(str(tender))
    assert docs == str(tender / "documents")
    assert sorted(os.listdir(tender / "documents" / "PriceBid")) == ["stest1.txt", "stest2.txt"]
    # Running again (each dashboard load does) keeps the folder as it is.
    assert downloads.extract_zip_to_docs(str(tender)) == docs
    assert downloads.verify_tender_download(str(tender))


@pytest.mark.parametrize("tool", ["bsdtar", "unar", "7z"])
def test_each_tool_unpacks_rar5(tmp_path, monkeypatch, tool):
    if not (shutil.which(tool) or (tool == "bsdtar" and HAS_BSDTAR)):
        pytest.skip(f"{tool} not installed")
    if tool == "7z" and subprocess.run([shutil.which("7z"), "t", RAR5],
                                       capture_output=True).returncode != 0:
        pytest.skip("this 7z build has no RAR codec")
    _only_tool(monkeypatch, tool)
    archive = tmp_path / "PriceBid.rar"
    shutil.copy(RAR5, archive)
    folder = downloads.extract_archive(str(archive))
    assert folder == str(tmp_path / "PriceBid")
    assert sorted(os.listdir(folder)) == ["stest1.txt", "stest2.txt"]
    assert not [n for n in os.listdir(tmp_path) if n.startswith(".extract-")]


@pytest.mark.skipif(not shutil.which("unar"), reason="unar not installed")
def test_unar_handles_solid_rar4(tmp_path):
    # bsdtar (the macOS default) cannot read solid RAR 4 archives; unar can.
    archive = tmp_path / "PriceBid.rar"
    shutil.copy(RAR4_SOLID, archive)
    folder = downloads.extract_archive(str(archive))
    assert folder and sorted(os.listdir(folder)) == ["file1.txt", "file2.txt"]


@pytest.mark.skipif(not HAS_ANY_TOOL, reason="no RAR tool installed")
def test_falls_back_when_a_tool_fails(tmp_path, monkeypatch):
    real = downloads._extract_commands
    monkeypatch.setattr(downloads, "_extract_commands",
                        lambda a, d: [["false"]] + real(a, d))
    archive = tmp_path / "PriceBid.rar"
    shutil.copy(RAR5, archive)
    folder = downloads.extract_archive(str(archive))
    assert folder and sorted(os.listdir(folder)) == ["stest1.txt", "stest2.txt"]


def test_broken_archive_leaves_nothing_behind(tmp_path):
    archive = tmp_path / "PriceBid.rar"
    archive.write_bytes(b"Rar!\x1a\x07\x00 not really")
    assert downloads.extract_archive(str(archive)) is None
    assert os.listdir(tmp_path) == ["PriceBid.rar"]


def test_nested_zip_cannot_escape_its_folder(tmp_path):
    archive = tmp_path / "BOQ.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../evil.txt", "x")
        z.writestr("ok.txt", "y")
    folder = downloads.extract_archive(str(archive))
    assert os.listdir(folder) == ["ok.txt"]
    assert not (tmp_path / "evil.txt").exists()


def test_rar_signature_check(tmp_path):
    good = tmp_path / "a.rar"
    shutil.copy(RAR5, good)
    bad = tmp_path / "b.rar"
    bad.write_bytes(b"<html>error</html>")
    assert downloads.verify_download_file(str(good))
    assert not downloads.verify_download_file(str(bad))


@pytest.fixture
def server(tmp_path):
    handler = functools.partial(file_server._QuietHandler, directory=str(tmp_path))
    httpd = file_server._ThreadingServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url):
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        resp = opener.open(url)
    except urllib.error.HTTPError as err:
        resp = err
    return resp.status, dict(resp.headers), resp.read()


@pytest.mark.skipif(not HAS_ANY_TOOL, reason="no RAR tool installed")
def test_clicking_rar_opens_its_folder(tmp_path, server):
    docs = tmp_path / "National Highways" / "T1" / "documents"
    docs.mkdir(parents=True)
    shutil.copy(RAR5, docs / "PriceBid.rar")
    base = f"{server}/National%20Highways/T1/documents/"

    status, headers, _ = _get(base + "PriceBid.rar")
    assert status == 302
    assert headers["Location"] == "/National%20Highways/T1/documents/PriceBid/"

    status, _, body = _get(base + "PriceBid/")
    assert status == 200 and b"stest1.txt" in body

    status, _, body = _get(base + "PriceBid.rar?download=1")
    assert status == 200 and body == open(RAR5, "rb").read()


def test_unreadable_rar_shows_a_page(tmp_path, server):
    docs = tmp_path / "Org" / "T1" / "documents"
    docs.mkdir(parents=True)
    (docs / "PriceBid.rar").write_bytes(b"Rar!\x1a\x07\x00 broken")
    status, headers, body = _get(f"{server}/Org/T1/documents/PriceBid.rar")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert b"PriceBid.rar?download=1" in body


def test_bundle_zip_still_downloads(tmp_path, server):
    tender = tmp_path / "Org" / "T1"
    tender.mkdir(parents=True)
    with zipfile.ZipFile(tender / "T1.zip", "w") as z:
        z.writestr("RFP.pdf", PDF)
    status, _, body = _get(f"{server}/Org/T1/T1.zip")
    assert status == 200 and body.startswith(b"PK")
