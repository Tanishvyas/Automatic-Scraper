"""Runs the enrichment steps against a real PostgreSQL database.

Skipped unless TEST_DB_NAME names a throwaway database (it is wiped).
Example: createdb tenders_test && TEST_DB_NAME=tenders_test pytest
"""
import os

import numpy as np
import pytest

TEST_DB = os.getenv("TEST_DB_NAME")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set TEST_DB_NAME to a throwaway database")


@pytest.fixture()
def db(monkeypatch):
    from tender_scraper import config, db as dbmod
    import psycopg2

    monkeypatch.setitem(config.DB_CONFIG, "dbname", TEST_DB)
    conn = psycopg2.connect(**config.DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS saved_search_hits, saved_searches, tender_documents, tenders, scraper_runs CASCADE")
    dbmod.init_db.clear()
    dbmod.init_db()
    yield cur
    cur.close()
    conn.close()


def _insert(cur, tid, title, emd="10,000", closes="20-Dec-2026 05:00 PM"):
    cur.execute("""
        INSERT INTO tenders (tender_id, title, organisation_chain, tender_category,
                             emd_amount, published_date, bid_submission_end_date)
        VALUES (%s, %s, 'PWD', 'Works', %s, '10-Dec-2026 10:00 AM', %s)
    """, (tid, title, emd, closes))


def _fake_embed(texts, is_query=False):
    out = []
    for t in texts:
        t = t.lower()
        v = np.array([("light" in t) + ("solar" in t), "road" in t, "medicine" in t, 0.1], dtype=np.float32)
        out.append(v / np.linalg.norm(v))
    return np.stack(out)


def test_enrichment_fills_fields_and_falls_back_locally(db, monkeypatch):
    from tender_scraper import enrich, semantic

    monkeypatch.setattr(semantic, "embeddings_available", lambda: True)
    monkeypatch.setattr(semantic, "embed_texts", _fake_embed)
    monkeypatch.setenv("TENDER_AI_DISABLE_LLM", "1")

    _insert(db, "T1", "Supply of solar street light", emd="1,00,000")
    _insert(db, "T2", "Construction of CC road", emd="NIL")
    _insert(db, "T3", "Something unclear", emd="N/A", closes="N/A")

    summary = enrich.run_enrichment()
    assert summary["embedded"] == 3
    assert summary["sectors"] == {"llm": 0, "similar": 0, "rules": 3}

    db.execute("SELECT tender_id, emd_value, closes_at IS NOT NULL, sector, array_length(embedding, 1) FROM tenders ORDER BY tender_id")
    rows = db.fetchall()
    assert rows[0][1] == 100000 and rows[0][2] and rows[0][3] == "Electrical & Power" and rows[0][4] == 4
    assert rows[1][1] == 0 and rows[1][3] == "Civil Works & Construction"
    assert rows[2][1] is None and rows[2][2] is False and rows[2][3] == "Other"

    # Second run has nothing left to do.
    again = enrich.run_enrichment()
    assert again["embedded"] == 0 and again["sectors"] == {"llm": 0, "similar": 0, "rules": 0}


def test_claude_labels_then_similar_tenders_reuse_them(db, monkeypatch):
    from tender_scraper import enrich, sectors, semantic

    monkeypatch.setattr(semantic, "embeddings_available", lambda: True)
    monkeypatch.setattr(semantic, "embed_texts", _fake_embed)
    monkeypatch.setattr(enrich, "MIN_LABELLED_FOR_SIMILAR", 2)
    monkeypatch.setattr(sectors, "llm_sectors",
                        lambda rows: {r["tender_id"]: "Electrical & Power" for r in rows})

    _insert(db, "A1", "Solar light poles")
    _insert(db, "A2", "Solar lantern supply")
    enrich.refresh_embeddings()
    assert enrich.refresh_sectors(use_llm=True)["llm"] == 2

    # Claude now fails: the new tender copies the sector of its similar,
    # Claude-labelled neighbours instead of using keyword rules.
    def broken(rows):
        raise RuntimeError("no credit")
    monkeypatch.setattr(sectors, "llm_sectors", broken)
    _insert(db, "A3", "Solar lantern for villages")
    enrich.refresh_embeddings()
    counts = enrich.refresh_sectors(use_llm=True)
    assert counts == {"llm": 0, "similar": 1, "rules": 0}
    db.execute("SELECT sector, sector_source FROM tenders WHERE tender_id = 'A3'")
    assert db.fetchone() == ("Electrical & Power", "similar")
