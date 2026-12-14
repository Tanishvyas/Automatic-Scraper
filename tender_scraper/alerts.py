"""Saved searches: remember a search and flag new tenders that match it.

A saved search stores the search box text and the dashboard filters. When it
is saved, everything it already matches is recorded as seen, so only tenders
found later count as new. ``check_saved_searches`` runs after every scan: it
records new matches, and if the search has an email address and SMTP is set
up in .env, sends one email listing them.
"""

import os
import smtplib
from email.message import EmailMessage

import pandas as pd
import psycopg2
import psycopg2.extras

from .config import DB_CONFIG
from . import search, semantic

# Filters a saved search may hold (the keyword arguments of filter_tenders).
FILTER_KEYS = ("smart", "org", "sector_choice", "portal_category", "closing",
               "emd_band", "strictness", "my_turnover", "max_months")


def _connect():
    conn = psycopg2.connect(**DB_CONFIG)
    conn.autocommit = True
    return conn


def load_open_tenders():
    """Tenders that have not closed yet, with the columns searches use."""
    conn = _connect()
    try:
        df = pd.read_sql("""
            SELECT tender_id, title, organisation_chain, reference_number, sector,
                   tender_category, product_category, emd_value, closes_at,
                   min_turnover, completion_months, facts_summary, embedding,
                   location, tender_value, first_seen_at
              FROM tenders
             WHERE closes_at IS NULL OR closes_at >= NOW()
        """, conn)
    finally:
        conn.close()
    return df


def _query_embedding(query, smart):
    if not (smart and query and semantic.embeddings_available()):
        return None
    try:
        return semantic.embed_texts([query], is_query=True)[0]
    except Exception:
        return None


def matches(df, saved, embed=_query_embedding):
    """Tender IDs in ``df`` that the saved search matches."""
    filters = {k: v for k, v in (saved.get("filters") or {}).items() if k in FILTER_KEYS}
    query = (saved.get("query") or "").strip()
    smart = filters.get("smart", True)
    embedding = embed(query, smart)
    result = search.filter_tenders(df, query, query_embedding=embedding, **filters)
    return [str(t) for t in result["tender_id"]]


def list_saved_searches():
    conn = _connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute("""
            SELECT s.id, s.name, s.query, s.filters, s.email, s.created_at, s.last_checked_at,
                   COUNT(h.tender_id) FILTER (WHERE NOT h.seen) AS new_matches,
                   COUNT(h.tender_id) AS all_matches
              FROM saved_searches s
              LEFT JOIN saved_search_hits h ON h.search_id = s.id
             GROUP BY s.id
             ORDER BY s.created_at
        """)
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def _record_hits(cur, search_id, tender_ids, seen):
    """Insert hits that are not recorded yet; returns the new tender IDs."""
    if not tender_ids:
        return []
    rows = psycopg2.extras.execute_values(cur, """
        INSERT INTO saved_search_hits (search_id, tender_id, seen, emailed)
        VALUES %s ON CONFLICT (search_id, tender_id) DO NOTHING
        RETURNING tender_id
    """, [(search_id, t, seen, seen) for t in tender_ids], fetch=True)
    return [r["tender_id"] if isinstance(r, dict) else r[0] for r in rows]


def create_saved_search(name, query, filters, email=None, df=None, embed=_query_embedding):
    """Save a search. What it matches today is recorded as already seen."""
    filters = {k: v for k, v in (filters or {}).items() if k in FILTER_KEYS}
    conn = _connect()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO saved_searches (name, query, filters, email, last_checked_at)
            VALUES (%s, %s, %s, %s, NOW()) RETURNING id
        """, (name.strip() or query or "Saved search", query or "",
              psycopg2.extras.Json(filters), (email or "").strip() or None))
        search_id = cur.fetchone()[0]
        df = load_open_tenders() if df is None else df
        current = matches(df, {"query": query, "filters": filters}, embed)
        psycopg2.extras.execute_values(cur, """
            INSERT INTO saved_search_hits (search_id, tender_id, seen, emailed) VALUES %s
            ON CONFLICT DO NOTHING
        """, [(search_id, t, True, True) for t in current])
        return search_id
    finally:
        cur.close()
        conn.close()


def delete_saved_search(search_id):
    conn = _connect()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM saved_searches WHERE id = %s", (search_id,))
    finally:
        cur.close()
        conn.close()


def new_matches(search_id):
    """Unseen tenders for one saved search, newest first."""
    conn = _connect()
    try:
        return pd.read_sql("""
            SELECT t.tender_id, t.title, t.organisation_chain, t.sector, t.closes_at,
                   t.emd_value, t.tender_value, t.facts_summary, t.pdf_url, h.matched_at
              FROM saved_search_hits h JOIN tenders t ON t.tender_id = h.tender_id
             WHERE h.search_id = %(id)s AND NOT h.seen
             ORDER BY h.matched_at DESC
        """, conn, params={"id": search_id})
    finally:
        conn.close()


def mark_seen(search_id):
    conn = _connect()
    cur = conn.cursor()
    try:
        cur.execute("UPDATE saved_search_hits SET seen = TRUE WHERE search_id = %s", (search_id,))
    finally:
        cur.close()
        conn.close()


# --------------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------------- #
def smtp_configured():
    return bool(os.getenv("SMTP_HOST"))


def _send_email(to, subject, body):
    message = EmailMessage()
    message["From"] = os.getenv("ALERT_FROM") or os.getenv("SMTP_USER") or "tender-alerts@localhost"
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    port = int(os.getenv("SMTP_PORT", "587"))
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=30) as server:
        if port != 25:
            server.starttls()
        if os.getenv("SMTP_USER"):
            server.login(os.environ["SMTP_USER"], os.getenv("SMTP_PASSWORD", ""))
        server.send_message(message)


def _email_body(saved, rows):
    lines = [f"{len(rows)} new tender(s) match your saved search \"{saved['name']}\".", ""]
    for row in rows:
        closes = row.get("closes_at")
        closes = closes.strftime("%d %b %Y %I:%M %p") if hasattr(closes, "strftime") else (closes or "unknown")
        lines.append(f"- {row.get('title') or 'Untitled'}")
        lines.append(f"  {row.get('tender_id')} | {row.get('organisation_chain') or ''} | closes {closes}")
        if row.get("facts_summary"):
            lines.append(f"  {str(row['facts_summary'])[:400]}")
        lines.append("")
    lines.append("Open the tender dashboard to see documents and details.")
    return "\n".join(lines)


def check_saved_searches(logger=None, send=_send_email, embed=_query_embedding):
    """Record new matches for every saved search and email them where asked.

    Returns {search name: number of new matches}.
    """
    saved_searches = list_saved_searches()
    if not saved_searches:
        return {}
    df = load_open_tenders()
    found = {}
    conn = _connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        for saved in saved_searches:
            ids = matches(df, saved, embed)
            fresh = _record_hits(cur, saved["id"], ids, seen=False)
            cur.execute("UPDATE saved_searches SET last_checked_at = NOW() WHERE id = %s", (saved["id"],))
            found[saved["name"]] = len(fresh)
            if fresh and logger:
                logger(f" Saved search '{saved['name']}': {len(fresh)} new matching tender(s).")
            if not saved.get("email") or not smtp_configured():
                continue
            cur.execute("""
                SELECT t.tender_id, t.title, t.organisation_chain, t.closes_at, t.facts_summary
                  FROM saved_search_hits h JOIN tenders t ON t.tender_id = h.tender_id
                 WHERE h.search_id = %s AND NOT h.emailed
                 ORDER BY t.closes_at NULLS LAST
            """, (saved["id"],))
            rows = cur.fetchall()
            if not rows:
                continue
            try:
                send(saved["email"], f"{len(rows)} new tender(s) for \"{saved['name']}\"", _email_body(saved, rows))
                cur.execute("UPDATE saved_search_hits SET emailed = TRUE WHERE search_id = %s AND NOT emailed",
                            (saved["id"],))
            except Exception as exc:
                if logger:
                    logger(f" Could not email alerts for '{saved['name']}': {exc}")
    finally:
        cur.close()
        conn.close()
    return found
