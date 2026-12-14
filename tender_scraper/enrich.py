"""Fill in the search and categorization fields for stored tenders.

``run_enrichment`` is safe to run any time: it only touches rows that still
need work, so it runs after every scan and from the dashboard button.

Steps, in order:
1. Typed copies of the portal's text fields: EMD as a number, dates as dates.
2. Title embeddings for meaning-based search (local model, free).
3. A sector for every tender: an AI model (Gemini, Groq or Claude, see
   llm.py) when a key is set, otherwise the most similar AI-labelled
   tenders, otherwise keyword rules.
4. Key facts from the downloaded documents (AI only, see facts.py).
5. Saved searches: record and email new matches (alerts.py).
"""

import re
from decimal import Decimal, InvalidOperation

import psycopg2
import psycopg2.extras

from .config import DB_CONFIG
from .expiry import parse_dt
from . import facts, sectors, semantic

LLM_BATCH_SIZE = 40
EMBED_BATCH_SIZE = 256
MIN_LABELLED_FOR_SIMILAR = 50


def parse_emd(value):
    """Turn the portal's EMD text into a number of rupees, or None.

    Handles Indian digit grouping ("1,00,000"), decimals, currency marks and
    words like "NIL" or "Exempted" (which mean zero).
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() == "N/A":
        return None
    if re.search(r"\b(nil|exempt(ed)?|not applicable|na)\b", text, re.IGNORECASE):
        return Decimal(0)
    match = re.search(r"\d[\d,]*(\.\d+)?", text)
    if not match:
        return None
    try:
        return Decimal(match.group(0).replace(",", ""))
    except InvalidOperation:
        return None


def _connect():
    return psycopg2.connect(**DB_CONFIG)


def refresh_typed_fields():
    """Fill emd_value, published_at and closes_at where they are missing."""
    conn = _connect()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT tender_id, emd_amount, published_date, bid_submission_end_date
              FROM tenders
             WHERE (emd_value IS NULL AND emd_amount IS NOT NULL)
                OR (published_at IS NULL AND published_date IS NOT NULL)
                OR (closes_at IS NULL AND bid_submission_end_date IS NOT NULL)
        """)
        updates = [
            (parse_emd(emd), parse_dt(published), parse_dt(closes), tid)
            for tid, emd, published, closes in cur.fetchall()
        ]
        if updates:
            psycopg2.extras.execute_batch(cur, """
                UPDATE tenders
                   SET emd_value = COALESCE(%s, emd_value),
                       published_at = COALESCE(%s, published_at),
                       closes_at = COALESCE(%s, closes_at)
                 WHERE tender_id = %s
            """, updates)
        conn.commit()
        return len(updates)
    finally:
        cur.close()
        conn.close()


def refresh_embeddings(logger=None):
    """Embed tenders that have no embedding from the current model."""
    if not semantic.embeddings_available():
        _log(logger, " Smart search is off: install sentence-transformers to enable it.")
        return 0
    conn = _connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    done = 0
    seen = set()
    try:
        while True:
            cur.execute("""
                SELECT tender_id, title, organisation_chain FROM tenders
                 WHERE embedding IS NULL OR embedding_model IS DISTINCT FROM %s
                 ORDER BY first_seen_at DESC LIMIT %s
            """, (semantic.EMBEDDING_MODEL, EMBED_BATCH_SIZE))
            rows = cur.fetchall()
            if not rows or rows[0]["tender_id"] in seen:
                break
            seen.update(r["tender_id"] for r in rows)
            vectors = semantic.embed_texts([semantic.tender_text(r) for r in rows])
            psycopg2.extras.execute_batch(cur, """
                UPDATE tenders SET embedding = %s, embedding_model = %s WHERE tender_id = %s
            """, [
                ([float(x) for x in vec], semantic.EMBEDDING_MODEL, row["tender_id"])
                for row, vec in zip(rows, vectors)
            ])
            conn.commit()
            done += len(rows)
            _log(logger, f" Indexed {done} tender(s) for smart search...")
        return done
    finally:
        cur.close()
        conn.close()


def refresh_sectors(logger=None, use_llm=None):
    """Give every tender without a sector one, best available method first."""
    if use_llm is None:
        use_llm = sectors.llm_available()
    conn = _connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    counts = {"llm": 0, "similar": 0, "rules": 0}
    try:
        cur.execute("""
            SELECT tender_id, title, organisation_chain, tender_category, product_category, embedding
              FROM tenders WHERE sector IS NULL ORDER BY first_seen_at DESC
        """)
        pending = cur.fetchall()
        if not pending:
            return counts

        labels = {}
        if use_llm:
            for start in range(0, len(pending), LLM_BATCH_SIZE):
                batch = pending[start:start + LLM_BATCH_SIZE]
                try:
                    got = sectors.llm_sectors(batch)
                except Exception as exc:
                    _log(logger, f" AI categorization stopped ({exc}); using local categorization for the rest.")
                    break
                for tid, sector in got.items():
                    labels[tid] = (sector, "llm")
                _log(logger, f" AI categorized {len(labels)} of {len(pending)} tender(s)...")

        remaining = [row for row in pending if row["tender_id"] not in labels]
        if remaining:
            labelled_matrix, labelled_sectors = _load_llm_labelled(cur)
            for row in remaining:
                sector = None
                if len(labelled_sectors) >= MIN_LABELLED_FOR_SIMILAR and row.get("embedding"):
                    vec, mask = semantic.embedding_matrix([row["embedding"]])
                    if mask[0]:
                        sector = sectors.similar_sector(vec[0], labelled_matrix, labelled_sectors)
                if sector:
                    labels[row["tender_id"]] = (sector, "similar")
                else:
                    text = f"{row.get('title') or ''} {row.get('product_category') or ''}"
                    labels[row["tender_id"]] = (sectors.rule_sector(text), "rules")

        psycopg2.extras.execute_batch(cur, """
            UPDATE tenders SET sector = %s, sector_source = %s
             WHERE tender_id = %s AND sector IS NULL
        """, [(sector, source, tid) for tid, (sector, source) in labels.items()])
        conn.commit()
        for sector, source in labels.values():
            counts[source] += 1
        return counts
    finally:
        cur.close()
        conn.close()


def reset_sectors(source=None):
    """Clear sectors (all, or only those from one method) so they are redone."""
    conn = _connect()
    cur = conn.cursor()
    try:
        if source:
            cur.execute("UPDATE tenders SET sector = NULL, sector_source = NULL WHERE sector_source = %s", (source,))
        else:
            cur.execute("UPDATE tenders SET sector = NULL, sector_source = NULL")
        conn.commit()
        return cur.rowcount
    finally:
        cur.close()
        conn.close()


def _load_llm_labelled(cur):
    cur.execute("""
        SELECT sector, embedding FROM tenders
         WHERE sector_source = 'llm' AND embedding IS NOT NULL
    """)
    rows = cur.fetchall()
    if not rows:
        return None, []
    matrix, mask = semantic.embedding_matrix([r["embedding"] for r in rows])
    kept = [r["sector"] for r, ok in zip(rows, mask) if ok]
    return matrix, kept


def run_enrichment(logger=None):
    """Run every step; each one is skipped or degraded on its own failure."""
    summary = {}
    for name, step in (
        ("typed", refresh_typed_fields),
        ("embedded", lambda: refresh_embeddings(logger)),
        ("sectors", lambda: refresh_sectors(logger)),
        ("facts", lambda: facts.refresh_facts(logger)),
        ("alerts", lambda: _check_alerts(logger)),
    ):
        try:
            summary[name] = step()
        except Exception as exc:
            summary[name] = None
            _log(logger, f" AI step '{name}' failed: {exc}")
    sec = summary.get("sectors") or {}
    if any(sec.values()):
        _log(logger, (
            f" Categorized {sum(sec.values())} tender(s): {sec['llm']} by AI, "
            f"{sec['similar']} by similarity, {sec['rules']} by keywords."
        ))
    fc = summary.get("facts") or {}
    if any(fc.values()):
        _log(logger, (
            f" Read document facts for {fc['read']} tender(s)"
            + (f"; {fc['no_text']} had no readable text (scanned)" if fc["no_text"] else "")
            + (f"; {fc['failed']} failed" if fc["failed"] else "") + "."
        ))
    return summary


def _check_alerts(logger):
    from . import alerts
    return alerts.check_saved_searches(logger)


def _log(logger, message):
    if logger:
        logger(message)
