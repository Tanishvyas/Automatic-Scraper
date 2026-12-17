"""The dashboard's web API (api.py), called the way the React app calls it.

Validation tests run anywhere. The rest need TEST_DB_NAME (a throwaway
database that gets wiped), like the other database tests.
"""
import os

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from tender_scraper import api, maintenance  # noqa: E402

TEST_DB = os.getenv("TEST_DB_NAME")
needs_db = pytest.mark.skipif(not TEST_DB, reason="set TEST_DB_NAME to a throwaway database")


@pytest.fixture()
def client(monkeypatch):
    # Skip the startup work (file server, reconciling the real download folder).
    monkeypatch.setitem(api._startup, "done", True)
    monkeypatch.setattr(api, "tenders_cache", api._TenderCache())
    return TestClient(api.app)


@pytest.fixture()
def db(monkeypatch, tmp_path):
    from tender_scraper import config, db as dbmod
    import psycopg2

    monkeypatch.setitem(config.DB_CONFIG, "dbname", TEST_DB)
    monkeypatch.setattr(maintenance, "DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(api, "DOWNLOAD_DIR", str(tmp_path))
    conn = psycopg2.connect(**config.DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS saved_search_hits, saved_searches, tender_documents, tenders, scraper_runs CASCADE")
    dbmod.init_db.clear()
    dbmod.init_db()
    yield cur, tmp_path
    cur.close()
    conn.close()


def _insert(cur, tid, title, org="PWD", pdf_path=None):
    cur.execute("""
        INSERT INTO tenders (tender_id, title, organisation_chain, tender_category,
                             emd_amount, published_date, bid_submission_end_date, pdf_path)
        VALUES (%s, %s, %s, 'Works', '10,000', '10-Dec-2026 10:00 AM', '20-Dec-2030 05:00 PM', %s)
    """, (tid, title, org, pdf_path))


def test_meta_lists_every_picker(client):
    body = client.get("/api/meta").json()
    assert "Open Tender" in body["tender_types"]
    assert body["sectors"] and body["closing_windows"][0] == "Any time"
    assert set(body["scan_defaults"]) == {"portals", "types", "categories", "products"}


def test_requests_are_validated(client):
    assert client.post("/api/tenders/query", json={"limit": "many"}).status_code == 422
    assert client.get("/api/tender").status_code == 422
    assert client.post("/api/tenders/delete", json={}).status_code == 400
    r = client.post("/api/tenders/delete", json={"all": True, "confirm": "yes"})
    assert r.status_code == 400 and "DELETE ALL" in r.json()["detail"]
    assert client.post("/api/saved-searches", json={"name": " ", "search": {"query": ""}}).status_code == 400


def test_openapi_documents_the_api(client):
    paths = client.get("/api/openapi.json").json()["paths"]
    assert "/api/tenders/query" in paths and "/api/scan/start" in paths


@needs_db
def test_search_detail_and_stats(client, db):
    cur, _ = db
    _insert(cur, "2026_PWD_1_1", "Construction of CC road in ward 4")
    _insert(cur, "2026_NHM_2_1", "Supply of medicines", org="NHM")

    stats = client.get("/api/stats").json()
    assert stats["total"] == 2 and stats["organisations"] == 2

    found = client.post("/api/tenders/query", json={"query": "road", "smart": False}).json()
    assert found["total_all"] == 2 and found["total"] == 1
    assert found["rows"][0]["tender_id"] == "2026_PWD_1_1"
    assert found["organisations"] == ["NHM", "PWD"]

    only_nhm = client.post("/api/tenders/query", json={"organisation": "NHM", "smart": False}).json()
    assert [r["tender_id"] for r in only_nhm["rows"]] == ["2026_NHM_2_1"]

    detail = client.get("/api/tender", params={"id": "2026_NHM_2_1"}).json()
    assert detail["title"] == "Supply of medicines" and "embedding" not in detail
    assert client.get("/api/tender", params={"id": "nope"}).status_code == 404


@needs_db
def test_delete_removes_rows_and_only_files_inside_the_download_folder(client, db, tmp_path_factory):
    cur, root = db
    inside = root / "PWD" / "2026_PWD_1_1"
    inside.mkdir(parents=True)
    (inside / "notice.pdf").write_bytes(b"%PDF-1.4")
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "keep.txt").write_text("keep")
    _insert(cur, "2026_PWD_1_1", "Road", pdf_path=str(inside))
    _insert(cur, "2026_X_9_1", "Outside path", pdf_path=str(outside))

    r = client.post("/api/tenders/delete", json={"ids": ["2026_PWD_1_1", "2026_X_9_1"]})
    assert r.json() == {"removed": 2}
    cur.execute("SELECT COUNT(*) FROM tenders")
    assert cur.fetchone()[0] == 0
    assert not inside.exists()
    assert (outside / "keep.txt").exists()


@needs_db
def test_saved_search_lifecycle(client, db):
    cur, _ = db
    _insert(cur, "2026_PWD_1_1", "Construction of CC road")
    created = client.post("/api/saved-searches", json={
        "name": "Roads", "search": {"query": "road", "smart": False}}).json()
    listed = client.get("/api/saved-searches").json()["searches"]
    assert [s["name"] for s in listed] == ["Roads"]
    assert client.get(f"/api/saved-searches/{created['id']}/new").status_code == 200
    assert client.post(f"/api/saved-searches/{created['id']}/seen").json() == {"ok": True}
    assert client.delete(f"/api/saved-searches/{created['id']}").json() == {"ok": True}
    assert client.get("/api/saved-searches").json()["searches"] == []


@needs_db
def test_scan_runs_are_listed(client, db):
    from tender_scraper.db import finish_scrape_run, start_scrape_run

    run_id = start_scrape_run("manual")
    finish_scrape_run(run_id, "completed", new_tender_count=3)
    runs = client.get("/api/runs").json()
    assert runs[0]["status"] == "completed" and runs[0]["new_tender_count"] == 3
