"""Drives the scraper against a local copy of the redesigned portal's layout.

tests/fixtures/mock_portal.html mimics the Dec 2026 portal: dropdowns,
CAPTCHA box, results table with a pager, and a tender details view with a
"Download as zip file" link. The CAPTCHA OCR is replaced with a stub.
"""
import functools
import http.server
import io
import os
import shutil
import threading
import zipfile

import pytest

playwright = pytest.importorskip("playwright.sync_api")

from tender_scraper import portal  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
MINIMAL_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
               b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")


@pytest.fixture()
def mock_site(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    shutil.copy(os.path.join(FIXTURES, "mock_portal.html"), site / "index.html")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("NIT.pdf", MINIMAL_PDF)
    (site / "tender_docs.zip").write_bytes(buf.getvalue())
    (site / "nit.pdf").write_bytes(MINIMAL_PDF)

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a, **k: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html#/TenderSearch"
    server.shutdown()


@pytest.fixture(autouse=True)
def chromium_path(monkeypatch):
    """Set PW_CHROMIUM_PATH to use a Chromium other than Playwright's own."""
    path = os.getenv("PW_CHROMIUM_PATH")
    if path:
        from playwright.sync_api import BrowserType
        original = BrowserType.launch
        monkeypatch.setattr(BrowserType, "launch",
                            lambda self, **kw: original(self, **{"executable_path": path, **kw}))


def _fake_fill(page, logger, attempt):
    from tender_scraper import captcha
    scope = captcha._captcha_scope(page)
    if scope is None:
        return "none", None
    # The first popup answer is wrong, to check the scraper recovers when
    # the image does not change.
    in_dialog = captcha._captcha_dialog(page) is not None
    answer = "WRONG1" if in_dialog and not _fake_fill.wrong_given else "AB12CD"
    _fake_fill.wrong_given = _fake_fill.wrong_given or in_dialog
    scope.locator("input#captcha").first.fill(answer)
    return "filled", captcha._scope_vis(scope, captcha.SEL_CAPTCHA_SUBMIT)


@pytest.fixture()
def stub_captcha(monkeypatch):
    from tender_scraper import captcha
    _fake_fill.wrong_given = False
    monkeypatch.setattr(portal, "LIMIT_RETRY_WAIT_MS", 0)
    for module in (portal, captcha):
        monkeypatch.setattr(module, "_fill_captcha_once", _fake_fill)
        monkeypatch.setattr(module, "_captcha_ocr_available", lambda: True)


def test_search_pages_and_details(mock_site, stub_captcha):
    logs = []
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        total = portal.run_search(page, mock_site, "Open Tender", "Works", "Civil Works - Roads", logs.append)
        assert total == 75
        assert page.evaluate("window.mockState.form") == {
            "Tender Type": "Open Tender", "Tender Category": "Works", "Product Category": "Civil Works - Roads"}

        portal.set_page_size(page, "60")
        rows = portal.result_rows(page)
        assert len(rows) == 60
        assert rows[0] == ("2026_MOCK_300000_1", "Mock Corporation||Unit 0")

        portal.open_tender(page, "2026_MOCK_300001_1")
        record = portal.details_to_record(portal.read_tender_details(page))
        assert record["tender_id"] == "2026_MOCK_300001_1"
        assert record["title"] == "Supply of LED street lights lot 1"
        assert record["organisation_chain"] == "Mock Corporation||Unit 1"
        assert record["emd_amount"] == "2,29,914"
        assert record["tender_value"] == "1,14,95,710"
        assert record["product_category"] == "Miscellaneous Works"
        assert record["pincode"] == "722183"
        assert record["bid_submission_end_date"] == "04-Jan-2027 03:00 PM"

        portal.back_to_results(page)
        assert len(portal.result_rows(page)) == 60
        assert portal.next_page(page) is True
        rows = portal.result_rows(page)
        assert len(rows) == 15 and rows[-1][0] == "2026_MOCK_300074_1"
        assert portal.next_page(page) is False
        # The 3rd click hit the view-limit popup; the wrong answer left the
        # same image up, so the popup was closed and the click repeated.
        assert page.evaluate("window.mockState.wrong") == 1
        browser.close()


@pytest.mark.skipif(not os.getenv("TEST_DB_NAME"), reason="set TEST_DB_NAME to a throwaway database")
def test_run_scraper_end_to_end(mock_site, stub_captcha, monkeypatch, tmp_path):
    import psycopg2
    from tender_scraper import config, db as dbmod, downloads, scraper

    monkeypatch.setitem(config.DB_CONFIG, "dbname", os.environ["TEST_DB_NAME"])
    conn = psycopg2.connect(**config.DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS saved_search_hits, saved_searches, tender_documents, tenders, scraper_runs CASCADE")
    dbmod.init_db.clear()

    downloads_dir = str(tmp_path / "downloads")
    monkeypatch.setattr(scraper, "DOWNLOAD_DIR", downloads_dir)
    if hasattr(downloads, "DOWNLOAD_DIR"):
        monkeypatch.setattr(downloads, "DOWNLOAD_DIR", downloads_dir)
    monkeypatch.setattr(scraper, "HEADLESS", True)
    monkeypatch.setattr(scraper.time, "sleep", lambda s: None)
    monkeypatch.setattr(scraper.random, "uniform", lambda a, b: 0)
    monkeypatch.setattr(scraper, "MAX_DOWNLOAD_RETRIES", 2)
    monkeypatch.setattr(scraper, "DOWNLOAD_WAIT_SECONDS", 2)
    monkeypatch.setitem(portal.PORTALS, "Mock portal", mock_site)

    # Stop after five tenders so the test stays quick. Every tender has a
    # notice PDF outside the zip. Tender 1 has no zip, tender 2's links do
    # nothing, tender 3's downloads open later, and tender 4's notice fails
    # until its page is reopened.
    stop = threading.Event()
    logs = []

    def log(msg):
        logs.append(msg)
        if sum("Verified" in m or "next scan" in m for m in logs) >= 5:
            stop.set()

    new = scraper.run_scraper(log, stop, {"portals": ["Mock portal"], "types": ["Open Tender"],
                                          "categories": ["Works"], "products": []})
    assert new == 5, "\n".join(logs)

    cur.execute("SELECT tender_id, title, tender_value, product_category, download_status "
                "FROM tenders ORDER BY tender_id")
    rows = cur.fetchall()
    assert [r[0] for r in rows] == [f"2026_MOCK_30000{i}_1" for i in range(5)]
    assert rows[1][1:4] == ("Supply of LED street lights lot 1", "1,14,95,710", "Miscellaneous Works")
    assert [r[4] for r in rows] == ["downloaded", "downloaded", "no_documents", "no_documents", "downloaded"]
    assert any("Reopening the tender page" in m for m in logs)
    zips = sorted(os.path.join(root, f) for root, _, files in os.walk(downloads_dir)
                  for f in files if f.endswith(".zip") and "temp_raw" not in root)
    assert len(zips) == 3
    for path in zips:  # Tenders 0 and 4: zip contents plus the notice.
        if "300001" in path:
            continue
        with zipfile.ZipFile(path) as archive:
            assert sorted(archive.namelist()) == ["NIT.pdf", "Tendernotice_1.pdf"], path
    cur.close()
    conn.close()
