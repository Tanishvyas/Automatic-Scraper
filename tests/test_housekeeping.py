"""Duplicate detection, expiry of closed tenders and saved scan settings."""
import json
import os
from datetime import datetime

import pandas as pd
import pytest

from tender_scraper import controller, expiry
from tender_scraper.duplicates import find_tender_duplicate_candidates

TEST_DB = os.getenv("TEST_DB_NAME")


def test_duplicates_by_normalised_id_and_metadata():
    frame = pd.DataFrame([
        {"tender_id": "2026_PWD_1_1", "reference_number": "R-1", "organisation_chain": "PWD", "title": "Road"},
        {"tender_id": " 2026_pwd_1_1 ", "reference_number": "R-9", "organisation_chain": "PWD", "title": "Other"},
        {"tender_id": "A", "reference_number": "REF/7", "organisation_chain": "NHM", "title": "Supply of drugs"},
        {"tender_id": "B", "reference_number": "ref 7", "organisation_chain": "nhm", "title": "Supply of Drugs!"},
        {"tender_id": "C", "reference_number": "N/A", "organisation_chain": "NHM", "title": "Supply of drugs"},
    ])
    out = find_tender_duplicate_candidates(frame)
    reasons = dict(zip(out["tender_id"].str.strip(), out["duplicate_match"]))
    assert reasons["2026_PWD_1_1"] == "Same normalized tender ID"
    assert reasons["A"] == reasons["B"] == "Same reference, organization and title"
    assert "C" not in reasons  # a missing reference is never a match


def test_no_duplicates_gives_empty_frame():
    assert find_tender_duplicate_candidates(pd.DataFrame([{"tender_id": "A"}, {"tender_id": "B"}])).empty
    assert find_tender_duplicate_candidates(pd.DataFrame()).empty


@pytest.mark.parametrize("text, expected", [
    ("20-Dec-2026 05:00 PM", datetime(2026, 12, 20, 17, 0)),
    ("20-Dec-2026 17:00", datetime(2026, 12, 20, 17, 0)),
    ("20-Dec-2026", datetime(2026, 12, 20)),
    ("20/12/2026 05:00 PM", datetime(2026, 12, 20, 17, 0)),
    ("N/A", None),
    ("", None),
    (None, None),
])
def test_expiry_parses_portal_dates(text, expected):
    assert expiry.parse_dt(text) == expected


@pytest.mark.skipif(not TEST_DB, reason="set TEST_DB_NAME to a throwaway database")
def test_expired_tenders_are_removed_with_their_folder(monkeypatch, tmp_path):
    from tender_scraper import config, db as dbmod
    import psycopg2

    monkeypatch.setitem(config.DB_CONFIG, "dbname", TEST_DB)
    conn = psycopg2.connect(**config.DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS saved_search_hits, saved_searches, tender_documents, tenders, scraper_runs CASCADE")
    dbmod.init_db.clear()
    dbmod.init_db()
    folder = tmp_path / "old"
    folder.mkdir()
    for tid, closes, path in (("OLD", "01-Jan-2020 05:00 PM", str(folder)),
                              ("OPEN", "01-Jan-2099 05:00 PM", None),
                              ("UNKNOWN", "N/A", None)):
        cur.execute("INSERT INTO tenders (tender_id, title, bid_submission_end_date, pdf_path) VALUES (%s, 't', %s, %s)",
                    (tid, closes, path))
    assert expiry.cleanup_expired_tenders() == 1
    cur.execute("SELECT tender_id FROM tenders ORDER BY tender_id")
    assert [r[0] for r in cur.fetchall()] == ["OPEN", "UNKNOWN"]
    assert not folder.exists()
    cur.close()
    conn.close()


def test_scan_settings_survive_a_restart(monkeypatch, tmp_path):
    path = tmp_path / "scan_settings.json"
    monkeypatch.setattr(controller, "SCAN_SETTINGS_FILE", str(path))
    assert controller.load_scan_settings() == controller.DEFAULT_SCAN_SETTINGS
    chosen = {"portals": ["etenders.gov.in (CPSEs)"], "types": ["Open Tender"],
              "categories": ["Works"], "products": []}
    controller.save_scan_settings(chosen)
    assert controller.load_scan_settings() == chosen
    path.write_text("not json")
    assert controller.load_scan_settings() == controller.DEFAULT_SCAN_SETTINGS
    path.write_text(json.dumps({"types": ["Limited Tender"], "extra": 1}))
    assert controller.load_scan_settings()["types"] == ["Limited Tender"]
