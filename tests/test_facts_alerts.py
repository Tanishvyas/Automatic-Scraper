"""Document facts (facts.py), the new filters, and saved-search alerts (alerts.py)."""
import os

import pandas as pd
import pytest

from tender_scraper import facts, search

TEST_DB = os.getenv("TEST_DB_NAME")
needs_db = pytest.mark.skipif(not TEST_DB, reason="set TEST_DB_NAME to a throwaway database")


def _text_pdf(text):
    """A one-page PDF whose text pypdf can read."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        b"<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj".encode() + body + b"endobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_document_text_reads_notice_first(tmp_path):
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "BOQ_note.txt").write_text("Bill of quantities. " * 5)
    (docs / "Tendernotice_1.pdf").write_bytes(_text_pdf("Minimum average annual turnover Rs 50 lakh"))
    (tmp_path / "temp_raw").mkdir()
    (tmp_path / "temp_raw" / "partial.txt").write_text("should be skipped " * 10)

    text = facts.document_text(str(tmp_path))
    assert text.index("Tendernotice_1.pdf") < text.index("BOQ_note.txt")
    assert "annual turnover Rs 50 lakh" in text
    assert "should be skipped" not in text
    assert len(facts.document_text(str(tmp_path), max_chars=300)) <= 300


def test_facts_summary():
    summary = facts.facts_summary({
        "summary": "Road repair in Bokaro.", "min_annual_turnover": "Rs 50 lakh",
        "completion_period": "6 months", "other_eligibility": ["Class A contractor"],
    })
    assert summary == ("Road repair in Bokaro. | Turnover: Rs 50 lakh | Completion: 6 months"
                       " | Eligibility: Class A contractor")
    assert facts.facts_summary(None) == ""


def test_turnover_and_completion_filters_keep_unknowns():
    df = pd.DataFrame({
        "tender_id": ["a", "b", "c"], "title": ["x", "y", "z"], "organisation_chain": ["o"] * 3,
        "min_turnover": [3_000_000, 20_000_000, None], "completion_months": [6, 24, None],
    })
    assert list(search.filter_tenders(df, my_turnover=5_000_000)["tender_id"]) == ["a", "c"]
    assert list(search.filter_tenders(df, max_months=12)["tender_id"]) == ["a", "c"]
    assert len(search.filter_tenders(df)) == 3


def test_keyword_search_looks_in_facts():
    df = pd.DataFrame({
        "tender_id": ["a", "b"], "title": ["Civil work", "Civil work"], "organisation_chain": ["o", "o"],
        "facts_summary": ["Eligibility: Class A contractor", ""],
    })
    assert list(search.filter_tenders(df, "class a contractor", smart=False)["tender_id"]) == ["a"]


@pytest.fixture()
def db(monkeypatch):
    from tender_scraper import config, db as dbmod
    import psycopg2

    monkeypatch.setitem(config.DB_CONFIG, "dbname", TEST_DB)
    conn = psycopg2.connect(**config.DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS saved_search_hits, saved_searches, tender_documents, "
                "tenders, scraper_runs CASCADE")
    dbmod.init_db.clear()
    dbmod.init_db()
    yield cur
    cur.close()
    conn.close()


def _insert(cur, tid, title, tender_dir=None, closes="2099-01-01 17:00"):
    cur.execute("""
        INSERT INTO tenders (tender_id, title, organisation_chain, tender_category,
                             download_status, pdf_path, closes_at)
        VALUES (%s, %s, 'PWD', 'Works', %s, %s, %s)
    """, (tid, title, "downloaded" if tender_dir else "pending", tender_dir, closes))


@needs_db
def test_refresh_facts_stores_and_skips(db, tmp_path):
    readable = tmp_path / "t1"
    (readable / "documents").mkdir(parents=True)
    (readable / "documents" / "NIT.pdf").write_bytes(_text_pdf("Completion period 6 months. " * 10))
    scanned = tmp_path / "t2"
    (scanned / "documents").mkdir(parents=True)
    _insert(db, "T1", "Road repair", str(readable))
    _insert(db, "T2", "Bridge", str(scanned))
    _insert(db, "T3", "Not downloaded")

    seen = []

    def fake_extract(row, text):
        seen.append((row["tender_id"], "Completion period 6 months" in text))
        return {"summary": "Road repair.", "min_turnover_rupees": 5_000_000, "completion_months": 6,
                "min_annual_turnover": "Rs 50 lakh"}, "stub-model"

    counts = facts.refresh_facts(extract=fake_extract)
    assert counts == {"read": 1, "no_text": 1, "failed": 0}
    assert seen == [("T1", True)]
    db.execute("SELECT tender_id, facts_status, min_turnover, completion_months, facts_summary, "
               "facts->>'summary' FROM tenders ORDER BY tender_id")
    rows = db.fetchall()
    assert rows[0] == ("T1", "done", 5_000_000, 6, "Road repair. | Turnover: Rs 50 lakh", "Road repair.")
    assert rows[1][1] == "no_text" and rows[2][1] is None
    # Nothing left to read on the next run.
    assert facts.refresh_facts(extract=fake_extract) == {"read": 0, "no_text": 0, "failed": 0}


@needs_db
def test_saved_search_flags_only_new_matches_and_emails(db):
    from tender_scraper import alerts

    _insert(db, "OLD1", "Supply of LED street lights")
    _insert(db, "OLD2", "Hiring of vehicles")
    no_embed = lambda query, smart: None  # noqa: E731
    search_id = alerts.create_saved_search("Lights", "street light", {"smart": False},
                                           email="buyer@example.com", embed=no_embed)

    _insert(db, "NEW1", "LED street light maintenance")
    _insert(db, "NEW2", "Road construction")
    _insert(db, "GONE", "Street light poles", closes="2000-01-01 10:00")
    sent = []
    os.environ["SMTP_HOST"] = "smtp.test"
    try:
        found = alerts.check_saved_searches(send=lambda *a: sent.append(a), embed=no_embed)
    finally:
        del os.environ["SMTP_HOST"]
    assert found == {"Lights": 1}
    assert list(alerts.new_matches(search_id)["tender_id"]) == ["NEW1"]
    assert len(sent) == 1 and sent[0][0] == "buyer@example.com" and "NEW1" in sent[0][2]
    assert "OLD1" not in sent[0][2]

    # A second check finds nothing new and sends nothing.
    assert alerts.check_saved_searches(send=lambda *a: sent.append(a), embed=no_embed) == {"Lights": 0}
    assert len(sent) == 1
    alerts.mark_seen(search_id)
    assert alerts.new_matches(search_id).empty
    alerts.delete_saved_search(search_id)
    assert alerts.list_saved_searches() == []
