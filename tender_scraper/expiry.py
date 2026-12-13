"""Auto-delete tenders once their bid submission window has closed."""

import os
import shutil
from datetime import datetime

import psycopg2

from .config import DB_CONFIG

# --------------------------------------------------------------------------- #
# Expiry cleanup (auto-delete once bid submission has closed)
# --------------------------------------------------------------------------- #
_DATE_FORMATS = (
    "%d-%b-%Y %I:%M %p",
    "%d-%b-%Y %H:%M",
    "%d-%b-%Y",
    "%d/%m/%Y %I:%M %p",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y %I:%M %p",
)


def parse_dt(value):
    if not value or str(value).strip().upper() in ("", "N/A"):
        return None
    text = str(value).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def cleanup_expired_tenders(logger=None):
    """Delete tenders (and their PDF folders) whose bid submission date passed."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
    except psycopg2.OperationalError:
        return 0
    cur = conn.cursor()
    try:
        cur.execute("SELECT tender_id, bid_submission_end_date, pdf_path FROM tenders")
    except psycopg2.Error:
        conn.rollback()
        cur.close()
        conn.close()
        return 0

    rows = cur.fetchall()
    now = datetime.now()
    deleted = 0
    for tid, end_str, pdf_path in rows:
        due = parse_dt(end_str)
        if due is None or due >= now:
            continue
        # Remove the PDFs from disk.
        if pdf_path and os.path.isdir(pdf_path):
            shutil.rmtree(pdf_path, ignore_errors=True)
        cur.execute("DELETE FROM tender_documents WHERE tender_id = %s", (tid,))
        cur.execute("DELETE FROM tenders WHERE tender_id = %s", (tid,))
        deleted += 1
        if logger:
            logger(f" Deleted expired tender {tid} (closed {end_str}).")
    conn.commit()
    cur.close()
    conn.close()
    return deleted
