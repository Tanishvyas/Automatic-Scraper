import streamlit as st
import pandas as pd
import psycopg2
from psycopg2.extras import execute_batch
import os
import io
import base64
import time
import zipfile
import shutil
import random
import re
import threading
import collections
import functools
import urllib.parse
import http.server
import socketserver
from datetime import datetime

import numpy as np
from PIL import Image
import pytesseract
from playwright.sync_api import sync_playwright
from sqlalchemy import create_engine

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Database settings come from environment variables (or a local .env file).
# Copy .env.example to .env and fill in your own values.
DB_CONFIG = {
    "dbname": os.getenv("DB_NAME", "tenders_db"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", ""),
    "host": os.getenv("DB_HOST", "localhost"),
    "port": os.getenv("DB_PORT", "5432"),
}

# Folder where every tender's PDFs/zip live (the "hard drive" location).
DOWNLOAD_DIR = os.path.abspath("tender_downloads")

# Tiny background HTTP server that serves DOWNLOAD_DIR so stored links are
# clickable straight from the browser.
FILE_SERVER_HOST = "localhost"
FILE_SERVER_PORT = 8503

# Point pytesseract at the tesseract binary (brew install on macOS).
_tess = shutil.which("tesseract") or "/opt/homebrew/bin/tesseract"
if os.path.exists(_tess):
    pytesseract.pytesseract.tesseract_cmd = _tess

st.set_page_config(page_title="Tender Scraper & Dashboard", layout="wide")


# --------------------------------------------------------------------------- #
# Local file server (clickable document links)
# --------------------------------------------------------------------------- #
class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Serve saved tender files, with an in-browser preview for spreadsheets.

    Browsers do not natively render legacy Excel files (.xls). For spreadsheet
    links, show an HTML table preview and provide a separate link to download the
    original file. PDFs and all other files continue through the normal handler.
    """

    EXCEL_EXTENSIONS = {".xls"}
    MAX_PREVIEW_ROWS = 5000

    def log_message(self, *args):  # silence per-request logging
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        file_path = self.translate_path(parsed.path)
        extension = os.path.splitext(file_path)[1].lower()

        if extension in self.EXCEL_EXTENSIONS and os.path.isfile(file_path):
            query = urllib.parse.parse_qs(parsed.query)
            if query.get("download") == ["1"]:
                self._send_original_spreadsheet(file_path)
            else:
                self._send_spreadsheet_preview(file_path, parsed.path)
            return

        super().do_GET()

    def _send_original_spreadsheet(self, file_path):
        """Send the saved spreadsheet as a download when explicitly requested."""
        import mimetypes

        try:
            file_size = os.path.getsize(file_path)
            content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
            filename = os.path.basename(file_path)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + urllib.parse.quote(filename, safe=""),
            )
            self.send_header("Content-Length", str(file_size))
            self.end_headers()
            with open(file_path, "rb") as source:
                shutil.copyfileobj(source, self.wfile)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError:
            self.send_error(404, "Spreadsheet is no longer available")

    def _send_spreadsheet_preview(self, file_path, request_path):
        """Render workbook sheets as HTML so clicking an Excel link opens a view."""
        import html

        download_href = html.escape(
            urllib.parse.quote(request_path, safe="/%") + "?download=1",
            quote=True,
        )
        filename = html.escape(os.path.basename(file_path))
        extension = os.path.splitext(file_path)[1].lower()
        engine = "xlrd" if extension == ".xls" else "openpyxl"

        try:
            sheets = pd.read_excel(
                file_path,
                sheet_name=None,
                dtype=object,
                engine=engine,
            )
            if not sheets:
                raise ValueError("No worksheets were found in this file.")

            sheet_html = []
            for sheet_name, frame in sheets.items():
                sheet_title = html.escape(str(sheet_name))
                total_rows = len(frame)
                preview = frame.iloc[: self.MAX_PREVIEW_ROWS]
                table = preview.to_html(
                    index=False,
                    border=0,
                    escape=True,
                    classes="spreadsheet-table",
                    na_rep="",
                )
                note = ""
                if total_rows > self.MAX_PREVIEW_ROWS:
                    note = (
                        f"<p class='note'>Showing the first {self.MAX_PREVIEW_ROWS:,} "
                        f"of {total_rows:,} data rows in this sheet. Download the original "
                        "file to view the remaining rows.</p>"
                    )
                sheet_html.append(
                    f"<section><h2>{sheet_title}</h2>{note}"
                    f"<div class='table-wrap'>{table}</div></section>"
                )
            body = "".join(sheet_html)
        except Exception as exc:
            body = (
                "<p class='error'>The spreadsheet preview could not be generated. "
                "You can still download the original file below.</p>"
                f"<p class='error-detail'>{html.escape(str(exc))}</p>"
            )

        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{filename}</title>
<style>
:root {{ color-scheme: light; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
       margin: 24px; color: #202124; background: #f7f8fa; }}
header {{ display: flex; gap: 16px; justify-content: space-between; align-items: center;
          flex-wrap: wrap; margin-bottom: 22px; }}
h1 {{ font-size: 22px; overflow-wrap: anywhere; margin: 0; }}
.download {{ display: inline-block; padding: 9px 13px; border: 1px solid #9aa0a6;
            border-radius: 6px; color: #174ea6; background: white; text-decoration: none; }}
section {{ margin: 20px 0 28px; }}
h2 {{ font-size: 17px; margin-bottom: 10px; }}
.table-wrap {{ overflow: auto; max-height: 75vh; background: white; border: 1px solid #dadce0;
               border-radius: 6px; }}
table.spreadsheet-table {{ border-collapse: collapse; font-size: 13px; white-space: pre-wrap; }}
table.spreadsheet-table th {{ position: sticky; top: 0; background: #e8f0fe; z-index: 1; }}
table.spreadsheet-table th, table.spreadsheet-table td {{ border: 1px solid #dadce0;
    padding: 7px 10px; text-align: left; vertical-align: top; min-width: 90px; max-width: 420px;
    overflow-wrap: anywhere; }}
.note {{ color: #5f6368; font-size: 13px; }}
.error {{ color: #b3261e; }} .error-detail {{ color: #5f6368; font-size: 12px; overflow-wrap: anywhere; }}
</style>
</head>
<body>
<header><h1>{filename}</h1><a class="download" href="{download_href}">Download original spreadsheet</a></header>
{body}
</body>
</html>"""
        payload = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


class _ThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@st.cache_resource
def start_file_server():
    """Serve DOWNLOAD_DIR over HTTP exactly once per process."""
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    handler = functools.partial(_QuietHandler, directory=DOWNLOAD_DIR)
    try:
        httpd = _ThreadingServer((FILE_SERVER_HOST, FILE_SERVER_PORT), handler)
    except OSError:
        # Port already in use (e.g. a previous run) — links still work.
        return None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def build_pdf_url(folder_path):
    """Turn an on-disk tender folder into a clickable file-server URL."""
    if not folder_path:
        return None
    try:
        rel = os.path.relpath(folder_path, DOWNLOAD_DIR)
    except Exception:
        return None
    parts = [urllib.parse.quote(p) for p in rel.split(os.sep) if p not in ("", ".")]
    return f"http://{FILE_SERVER_HOST}:{FILE_SERVER_PORT}/" + "/".join(parts) + "/"


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
def normalize_tender_id(value):
    """Canonical comparison key without changing the portal's displayed ID."""
    if value is None:
        return ""
    return "".join(str(value).split()).casefold()


def normalize_source_url(value):
    """Normalize a tender detail URL for reliable repeat-scan matching."""
    if not value:
        return ""
    try:
        parsed = urllib.parse.urlsplit(str(value).strip())
        path = parsed.path.rstrip("/") or "/"
        return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, ""))
    except Exception:
        return str(value).strip()


@st.cache_resource
def init_db():
    """Create/migrate schema once per process; preserve existing tender data."""
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tenders (
                tender_id VARCHAR PRIMARY KEY,
                reference_number VARCHAR,
                organisation_chain VARCHAR,
                tender_type VARCHAR,
                tender_category VARCHAR,
                emd_amount VARCHAR,
                title TEXT,
                published_date VARCHAR,
                bid_submission_end_date VARCHAR,
                bid_opening_date VARCHAR,
                pdf_path TEXT,
                pdf_url TEXT,
                source_url TEXT,
                download_status VARCHAR NOT NULL DEFAULT 'pending',
                download_attempts INTEGER NOT NULL DEFAULT 0,
                download_error TEXT,
                last_download_attempt TIMESTAMP,
                first_seen_at TIMESTAMPTZ,
                last_seen_at TIMESTAMPTZ
            )
        """)
        # Migrations for databases created by previous versions of the scraper.
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS pdf_path TEXT")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS pdf_url TEXT")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS source_url TEXT")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS download_status VARCHAR NOT NULL DEFAULT 'pending'")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS download_attempts INTEGER NOT NULL DEFAULT 0")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS download_error TEXT")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS last_download_attempt TIMESTAMP")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS first_seen_at TIMESTAMPTZ")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ")
        # Historical rows are deliberately not reported as newly discovered.
        cur.execute("UPDATE tenders SET first_seen_at = TO_TIMESTAMP(0) WHERE first_seen_at IS NULL")
        cur.execute("UPDATE tenders SET last_seen_at = NOW() WHERE last_seen_at IS NULL")
        cur.execute("ALTER TABLE tenders ALTER COLUMN first_seen_at SET DEFAULT NOW()")
        cur.execute("ALTER TABLE tenders ALTER COLUMN first_seen_at SET NOT NULL")
        cur.execute("ALTER TABLE tenders ALTER COLUMN last_seen_at SET DEFAULT NOW()")
        cur.execute("ALTER TABLE tenders ALTER COLUMN last_seen_at SET NOT NULL")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS tender_documents (
                id SERIAL PRIMARY KEY,
                tender_id VARCHAR NOT NULL,
                filename VARCHAR NOT NULL,
                file_path TEXT NOT NULL,
                file_sha256 CHAR(64),
                file_size BIGINT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("ALTER TABLE tender_documents ADD COLUMN IF NOT EXISTS file_sha256 CHAR(64)")
        cur.execute("ALTER TABLE tender_documents ADD COLUMN IF NOT EXISTS file_size BIGINT")
        cur.execute("ALTER TABLE tender_documents ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()")

        # The current application maintains one archive record per tender. Repair
        # legacy orphan/duplicate records before enforcing those invariants.
        cur.execute("""
            DELETE FROM tender_documents d
             WHERE d.tender_id IS NULL OR d.filename IS NULL OR d.file_path IS NULL
                OR NOT EXISTS (SELECT 1 FROM tenders t WHERE t.tender_id = d.tender_id)
        """)
        cur.execute("""
            DELETE FROM tender_documents older
             USING tender_documents newer
             WHERE older.tender_id = newer.tender_id AND older.id < newer.id
        """)
        cur.execute("ALTER TABLE tender_documents ALTER COLUMN tender_id SET NOT NULL")
        cur.execute("ALTER TABLE tender_documents ALTER COLUMN filename SET NOT NULL")
        cur.execute("ALTER TABLE tender_documents ALTER COLUMN file_path SET NOT NULL")
        cur.execute("""
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                     WHERE conname = 'fk_tender_documents_tender_id'
                       AND conrelid = 'tender_documents'::regclass
                ) THEN
                    ALTER TABLE tender_documents
                    ADD CONSTRAINT fk_tender_documents_tender_id
                    FOREIGN KEY (tender_id) REFERENCES tenders(tender_id) ON DELETE CASCADE;
                END IF;
            END $$;
        """)
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_tender_documents_one_per_tender ON tender_documents (tender_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tender_documents_sha256 ON tender_documents (file_sha256) WHERE file_sha256 IS NOT NULL")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenders_source_url ON tenders (source_url) WHERE source_url IS NOT NULL")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenders_first_seen ON tenders (first_seen_at DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenders_normalized_id ON tenders (LOWER(REGEXP_REPLACE(BTRIM(tender_id), '[[:space:]]+', '', 'g')))")

        # If a previous database already contains casing/whitespace variants,
        # retain them and report them in the UI instead of deleting user data.
        cur.execute("""
            SELECT 1 FROM tenders
             GROUP BY LOWER(REGEXP_REPLACE(BTRIM(tender_id), '[[:space:]]+', '', 'g'))
            HAVING COUNT(*) > 1
             LIMIT 1
        """)
        normalized_id_collisions_exist = cur.fetchone() is not None
        if not normalized_id_collisions_exist:
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_tenders_normalized_id ON tenders (LOWER(REGEXP_REPLACE(BTRIM(tender_id), '[[:space:]]+', '', 'g')))")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS scraper_runs (
                id BIGSERIAL PRIMARY KEY,
                trigger_source VARCHAR NOT NULL DEFAULT 'manual',
                status VARCHAR NOT NULL DEFAULT 'running',
                started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                finished_at TIMESTAMPTZ,
                new_tender_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_scraper_runs_started_at ON scraper_runs (started_at DESC)")
        cur.execute("""
            UPDATE scraper_runs
               SET status = 'interrupted', finished_at = NOW(),
                   error_message = COALESCE(error_message, 'Application stopped before this scan finished.')
             WHERE status = 'running' AND started_at < NOW() - INTERVAL '12 hours'
        """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return True


def load_tender_identity_map():
    """Map normalized IDs to their existing canonical database IDs."""
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("SELECT tender_id FROM tenders ORDER BY first_seen_at ASC, tender_id ASC")
        identity_map = {}
        for (tender_id,) in cur.fetchall():
            identity_map.setdefault(normalize_tender_id(tender_id), tender_id)
        return identity_map
    finally:
        cur.close()
        conn.close()


def load_seen_tenders():
    return set(load_tender_identity_map().keys())


def load_source_url_map():
    """Map previously seen portal detail URLs to their database tender IDs."""
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("SELECT source_url, tender_id FROM tenders WHERE source_url IS NOT NULL")
        result = {}
        for source_url, tender_id in cur.fetchall():
            key = normalize_source_url(source_url)
            if key:
                result.setdefault(key, tender_id)
        return result
    finally:
        cur.close()
        conn.close()


def save_detailed_tenders(new_tenders):
    """Insert new rows and refresh metadata/source URL for existing tenders.

    The returned count includes only rows actually inserted, so duplicate
    listings don't inflate the new-tender counter or create duplicate records.
    """
    if not new_tenders:
        return 0
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    inserted_count = 0
    insert_query = """
        INSERT INTO tenders (
            tender_id, reference_number, organisation_chain, tender_type,
            tender_category, emd_amount, title, published_date,
            bid_submission_end_date, bid_opening_date, pdf_path, pdf_url,
            source_url, first_seen_at, last_seen_at
        ) VALUES (
            %(tender_id)s, %(reference_number)s, %(organisation_chain)s, %(tender_type)s,
            %(tender_category)s, %(emd_amount)s, %(title)s, %(published_date)s,
            %(bid_submission_end_date)s, %(bid_opening_date)s, %(pdf_path)s, %(pdf_url)s,
            %(source_url)s, NOW(), NOW()
        ) ON CONFLICT DO NOTHING
        RETURNING tender_id
    """
    update_query = """
        UPDATE tenders SET
            reference_number = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), reference_number),
            organisation_chain = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), organisation_chain),
            tender_type = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), tender_type),
            tender_category = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), tender_category),
            emd_amount = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), emd_amount),
            title = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), title),
            published_date = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), published_date),
            bid_submission_end_date = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), bid_submission_end_date),
            bid_opening_date = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), bid_opening_date),
            source_url = COALESCE(NULLIF(%s, ''), source_url),
            last_seen_at = NOW()
        WHERE tender_id = %s
    """
    try:
        for tender in new_tenders:
            tender.setdefault("pdf_path", None)
            tender.setdefault("pdf_url", None)
            tender.setdefault("source_url", None)
            cur.execute(insert_query, tender)
            inserted = cur.fetchone()
            if inserted:
                inserted_count += 1
            else:
                cur.execute(update_query, (
                    tender.get("reference_number"),
                    tender.get("organisation_chain"),
                    tender.get("tender_type"),
                    tender.get("tender_category"),
                    tender.get("emd_amount"),
                    tender.get("title"),
                    tender.get("published_date"),
                    tender.get("bid_submission_end_date"),
                    tender.get("bid_opening_date"),
                    tender.get("source_url"),
                    tender.get("tender_id"),
                ))
                # This fallback is mainly for a concurrently inserted casing
                # variant when a normalized unique index is active.
                if cur.rowcount == 0:
                    cur.execute("""
                        SELECT tender_id FROM tenders
                         WHERE LOWER(REGEXP_REPLACE(BTRIM(tender_id), '[[:space:]]+', '', 'g')) = LOWER(REGEXP_REPLACE(BTRIM(%s), '[[:space:]]+', '', 'g'))
                         ORDER BY first_seen_at ASC LIMIT 1
                    """, (tender.get("tender_id"),))
                    existing = cur.fetchone()
                    if existing:
                        cur.execute(update_query, (
                            tender.get("reference_number"), tender.get("organisation_chain"),
                            tender.get("tender_type"), tender.get("tender_category"),
                            tender.get("emd_amount"), tender.get("title"),
                            tender.get("published_date"), tender.get("bid_submission_end_date"),
                            tender.get("bid_opening_date"), tender.get("source_url"), existing[0],
                        ))
        conn.commit()
        return inserted_count
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _file_sha256_and_size(file_path):
    """Calculate a streaming SHA-256 hash for a saved archive."""
    digest = __import__("hashlib").sha256()
    size = 0
    with open(file_path, "rb") as source:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def save_document_to_db(tender_id, filename, file_path):
    """Store the current verified archive, plus a content hash for duplicate detection."""
    file_sha256, file_size = _file_sha256_and_size(file_path)
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM tender_documents WHERE tender_id = %s", (tender_id,))
        cur.execute("""
            INSERT INTO tender_documents (tender_id, filename, file_path, file_sha256, file_size)
            VALUES (%s, %s, %s, %s, %s)
        """, (tender_id, filename, file_path, file_sha256, file_size))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def start_scrape_run(trigger_source):
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO scraper_runs (trigger_source, status) VALUES (%s, 'running') RETURNING id",
            (trigger_source,),
        )
        run_id = cur.fetchone()[0]
        conn.commit()
        return run_id
    finally:
        cur.close()
        conn.close()


def finish_scrape_run(run_id, status, new_tender_count=0, error_message=None):
    if run_id is None:
        return
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("""
            UPDATE scraper_runs SET status = %s, finished_at = NOW(),
                   new_tender_count = %s, error_message = %s
             WHERE id = %s
        """, (status, int(new_tender_count or 0), error_message, run_id))
        conn.commit()
    finally:
        cur.close()
        conn.close()


def load_recent_scrape_runs(limit=10):
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT id, trigger_source, status, started_at, finished_at,
                   new_tender_count, error_message
              FROM scraper_runs ORDER BY started_at DESC LIMIT %s
        """, (int(limit),))
        columns = [desc[0] for desc in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)
    finally:
        cur.close()
        conn.close()


def count_recent_tenders(hours=24):
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) FROM tenders WHERE first_seen_at >= NOW() - (%s * INTERVAL '1 hour')", (int(hours),))
        return int(cur.fetchone()[0])
    finally:
        cur.close()
        conn.close()


def load_duplicate_document_hashes(limit=50):
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT file_sha256, COUNT(*) AS copies,
                   STRING_AGG(tender_id, ', ' ORDER BY tender_id) AS tender_ids,
                   STRING_AGG(filename, ', ' ORDER BY filename) AS filenames
              FROM tender_documents
             WHERE file_sha256 IS NOT NULL
             GROUP BY file_sha256
            HAVING COUNT(*) > 1
             ORDER BY copies DESC LIMIT %s
        """, (int(limit),))
        columns = [desc[0] for desc in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)
    finally:
        cur.close()
        conn.close()


def backfill_missing_document_hashes(max_files=500):
    """Hash existing database-linked archives in bounded batches."""
    max_files = max(1, int(max_files))
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT tender_id, file_path FROM tender_documents
             WHERE file_sha256 IS NULL ORDER BY id LIMIT %s
        """, (max_files,))
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()

    updates = []
    missing = 0
    failed = 0
    for tender_id, file_path in rows:
        if not file_path or not os.path.isfile(file_path):
            missing += 1
            continue
        try:
            digest, file_size = _file_sha256_and_size(file_path)
            updates.append((digest, file_size, tender_id))
        except OSError:
            failed += 1

    if updates:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        try:
            cur.executemany("""
                UPDATE tender_documents
                   SET file_sha256 = %s, file_size = %s
                 WHERE tender_id = %s AND file_sha256 IS NULL
            """, updates)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) FROM tender_documents WHERE file_sha256 IS NULL")
        remaining = int(cur.fetchone()[0])
    finally:
        cur.close()
        conn.close()
    return {"hashed": len(updates), "missing": missing, "failed": failed, "remaining": remaining}


MAX_DOWNLOAD_RETRIES = 3


def _verify_zip_archive(file_path):
    """Check ZIP integrity and validate recognizable document members."""
    try:
        with zipfile.ZipFile(file_path, "r") as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
            if not members or not any(item.file_size > 0 for item in members):
                return False
            if archive.testzip() is not None:
                return False

            ole_signature = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
            for item in members:
                extension = os.path.splitext(item.filename)[1].lower()
                if extension not in {".pdf", ".xls"}:
                    continue
                with archive.open(item, "r") as member:
                    head = member.read(4096)
                if extension == ".pdf":
                    with archive.open(item, "r") as member:
                        member.seek(max(0, item.file_size - 4096))
                        tail = member.read(4096)
                    if b"%PDF-" not in head or b"%%EOF" not in tail:
                        return False
                if extension == ".xls":
                    lowered = head.lstrip().lower()
                    valid_xls = (
                        (head.startswith(ole_signature) and item.file_size >= 512)
                        or head.startswith(b"PK\x03\x04")
                        or (b"spreadsheet" in lowered and b"xml" in lowered)
                        or (b"<table" in lowered and (b"<html" in lowered or b"<!doctype html" in lowered))
                    )
                    if not valid_xls:
                        return False
            return True
    except Exception:
        return False


def verify_download_file(file_path):
    """Return True only when a saved download is non-empty and plausibly intact."""
    try:
        if not os.path.isfile(file_path) or os.path.getsize(file_path) <= 0:
            return False
        extension = os.path.splitext(file_path)[1].lower()
        with open(file_path, "rb") as source:
            head = source.read(4096)

        if extension in {".zip", ".xlsx", ".xlsm", ".docx", ".pptx", ".odt", ".ods"}:
            return zipfile.is_zipfile(file_path) and _verify_zip_archive(file_path)

        if extension == ".pdf":
            with open(file_path, "rb") as source:
                source.seek(max(0, os.path.getsize(file_path) - 4096))
                tail = source.read(4096)
            return b"%PDF-" in head and b"%%EOF" in tail

        if extension == ".xls":
            # Most .xls files are OLE compound files. A few portals export
            # SpreadsheetML or HTML tables with an .xls suffix.
            ole_signature = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
            lowered = head.lstrip().lower()
            if zipfile.is_zipfile(file_path):
                return _verify_zip_archive(file_path)
            return (
                (head.startswith(ole_signature) and os.path.getsize(file_path) >= 512)
                or (b"spreadsheet" in lowered and b"xml" in lowered)
                or (b"<table" in lowered and (b"<html" in lowered or b"<!doctype html" in lowered))
            )

        # A challenge/error page sometimes gets saved with an unexpected
        # filename. Do not count a plain HTML page as a successful document.
        lowered = head.lstrip().lower()
        if lowered.startswith((b"<!doctype html", b"<html")):
            return b"<table" in lowered and (b"spreadsheet" in lowered or extension == ".xls")
        return True
    except Exception:
        return False


def verify_tender_download(tender_dir):
    """Validate an existing tender archive or its extracted document files."""
    if not tender_dir or not os.path.isdir(tender_dir):
        return False

    try:
        # The normal workflow stores one verified ZIP in the tender directory.
        for name in os.listdir(tender_dir):
            candidate = os.path.join(tender_dir, name)
            if name.lower().endswith(".zip") and verify_download_file(candidate):
                return True

        # Fallback for older runs that left only an extracted documents folder.
        docs_dir = os.path.join(tender_dir, "documents")
        if os.path.isdir(docs_dir):
            files = [
                os.path.join(root, name)
                for root, _dirs, names in os.walk(docs_dir)
                for name in names
                if name != ".DS_Store"
            ]
            if files and all(verify_download_file(path) for path in files):
                return True
    except OSError:
        return False
    return False


def set_tender_download_state(
    tender_id, status, tender_dir=None, pdf_url=None, error=None, increment_attempt=False
):
    """Persist resumable download state independently from tender discovery."""
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("""
            UPDATE tenders
               SET download_status = %s,
                   download_attempts = download_attempts + %s,
                   download_error = %s,
                   last_download_attempt = CASE WHEN %s THEN NOW() ELSE last_download_attempt END,
                   pdf_path = COALESCE(%s, pdf_path),
                   pdf_url = %s
             WHERE tender_id = %s
        """, (
            status,
            1 if increment_attempt else 0,
            error,
            increment_attempt,
            tender_dir,
            pdf_url,
            tender_id,
        ))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def reconcile_existing_downloads(logger=None):
    """Find intact files from prior runs and mark those tenders as complete.

    This is what makes restarts safe: a crash after a file landed but before the
    final database update does not force a duplicate download on the next run.
    """
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    try:
        cur.execute("SELECT tender_id, pdf_path FROM tenders")
        tender_rows = cur.fetchall()
        cur.execute("SELECT tender_id, file_path FROM tender_documents WHERE file_path IS NOT NULL")
        document_rows = cur.fetchall()

        dirs_by_tender = collections.defaultdict(list)
        for tender_id, pdf_path in tender_rows:
            if pdf_path:
                dirs_by_tender[str(tender_id)].append(pdf_path)
        for tender_id, file_path in document_rows:
            parent = os.path.dirname(file_path) if file_path else ""
            if parent:
                dirs_by_tender[str(tender_id)].append(parent)

        completed = set()
        for tender_id, pdf_path in tender_rows:
            tid = str(tender_id)
            candidates = list(dict.fromkeys(dirs_by_tender.get(tid, [])))
            verified = False
            for directory in candidates:
                if verify_tender_download(directory):
                    docs_dir = extract_zip_to_docs(directory)
                    view_url = build_pdf_url(docs_dir or directory)
                    cur.execute("""
                        UPDATE tenders
                           SET download_status = 'downloaded',
                               download_error = NULL,
                               pdf_path = %s,
                               pdf_url = %s
                         WHERE tender_id = %s
                    """, (directory, view_url, tender_id))
                    completed.add(normalize_tender_id(tid))
                    verified = True
                    break
            if not verified:
                # A prior process may have crashed while marked "downloading",
                # or a formerly complete archive may have disappeared/corrupted.
                # Make it visibly retryable and remove stale dashboard links.
                cur.execute("""
                    UPDATE tenders
                       SET download_status = CASE
                               WHEN download_status IN ('downloading', 'downloaded') THEN 'pending'
                               ELSE download_status
                           END,
                           download_error = CASE
                               WHEN download_status IN ('downloading', 'downloaded')
                               THEN COALESCE(download_error, 'Saved files are missing or failed verification; retry pending.')
                               ELSE download_error
                           END,
                           pdf_url = NULL
                     WHERE tender_id = %s
                """, (tender_id,))
        conn.commit()
        if logger and completed:
            logger(f"Resume check: verified {len(completed)} previously saved tender download(s).")
        return completed
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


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


# --------------------------------------------------------------------------- #
# CAPTCHA solving (OCR)
# --------------------------------------------------------------------------- #
SEL_CAPTCHA_IMG = (
    "#captchaImage, img#captchaImage, img[src*='captcha'], img[src*='Captcha'], "
    "img[id*='aptcha'], img[name*='aptcha']"
)
SEL_CAPTCHA_INPUT = (
    "#captchaText, input[id*='aptcha'], input[name*='aptcha'], "
    "input[id*='Captcha'], input[name*='Captcha']"
)
SEL_CAPTCHA_SUBMIT = (
    # Match "Submit" specifically — NOT the adjacent "Cancel" button, so we never
    # use a bare input[type='submit'] (which would also match Cancel).
    "#Submit, input[value='Submit' i], input[name='Submit' i], "
    "button:has-text('Submit'), a:has-text('Submit')"
)
# The "Refresh" button (id="captcha") swaps in a new captcha image.
SEL_CAPTCHA_REFRESH = "#captcha, button:has-text('Refresh')"


def _vis(page, selector):
    """Return the first matching locator if it exists and is visible, else None."""
    loc = page.locator(selector).first
    try:
        if loc.count() > 0 and loc.is_visible():
            return loc
    except Exception:
        pass
    return None


_CAPTCHA_LEN = 6  # eTenders captcha input has maxlength="6"
_WHITELIST = (
    "-c tessedit_char_whitelist="
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)


def _base_gray(png_bytes, sat_thr=35):
    """Flatten the captcha onto white and strip COLOURED noise.

    The eTenders captcha is dark-grey text on transparency, peppered with
    coloured dots and coloured strike-through lines. The text is near-greyscale
    (low saturation) while the noise is strongly coloured (high saturation), so
    we wipe any pixel whose saturation exceeds ``sat_thr`` to white. Returns a
    uint8 greyscale array (255 = background).
    """
    im = Image.open(io.BytesIO(png_bytes))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        flat = Image.alpha_composite(bg, im).convert("RGB")
    else:
        flat = im.convert("RGB")
    arr = np.asarray(flat).astype(np.int16)
    sat = arr.max(2) - arr.min(2)
    gray = np.asarray(flat.convert("L")).astype(np.uint8)
    return np.where(sat > sat_thr, 255, gray).astype(np.uint8)


# --- ddddocr: purpose-built offline captcha OCR (primary engine) ----------- #
_DDDDOCR = None
_DDDDOCR_TRIED = False
_DDDDOCR_LOCK = threading.Lock()


def _get_ddddocr():
    """Lazily build one DdddOcr instance (loads a ~76MB ONNX model once).
    Returns None if ddddocr isn't installed."""
    global _DDDDOCR, _DDDDOCR_TRIED
    with _DDDDOCR_LOCK:
        if _DDDDOCR_TRIED:
            return _DDDDOCR
        _DDDDOCR_TRIED = True
        try:
            import ddddocr
            _DDDDOCR = ddddocr.DdddOcr(show_ad=False)
        except Exception:
            _DDDDOCR = None
        return _DDDDOCR


# Letters whose lowercase form is x-height ONLY (no ascender/descender). For
# these, upper- vs lower-case differs essentially by height, which ddddocr can't
# see — so we recover case from the glyph's height. Every other letter (b,d,k,t,
# g,p,… and shape-distinct A/B/D/E…) is left to ddddocr's shape-based reading.
_XHEIGHT_LETTERS = set("acemnorsuvwxz")


def _ddddocr_read(png_bytes, ocr):
    """ddddocr reading of the (colour-cleaned) captcha, with case recovered from
    per-character glyph height. eTenders' captcha is case-sensitive but ddddocr
    lowercases its output, so this restores the upper-case characters."""
    gray = _base_gray(png_bytes)          # 255 = background, text is dark
    h, w = gray.shape
    buf = io.BytesIO()
    Image.fromarray(gray).convert("RGB").save(buf, format="PNG")
    res = ocr.classification(buf.getvalue(), probability=True)
    text = re.sub(r"[^A-Za-z0-9]", "", res.get("text", "") if isinstance(res, dict) else str(res))
    if not text:
        return ""

    # Map ddddocr's CTC slices to per-character x-ranges (greedy decode).
    try:
        charset = res["charset"]
        probs = np.array(res["probabilities"])
        probs = probs[:, 0, :] if probs.ndim == 3 else probs
        n_slices = probs.shape[0]
        idx = probs.argmax(1)
        runs = []
        i = 0
        while i < n_slices:
            k = int(idx[i])
            ch = charset[k] if 0 <= k < len(charset) else ""
            if ch.strip():
                j = i
                while j < n_slices and int(idx[j]) == k:
                    j += 1
                runs.append((ch, i, j))
                i = j
            else:
                i += 1
        run_text = re.sub(r"[^A-Za-z0-9]", "", "".join(r[0] for r in runs))
        if run_text != text:
            return text  # decode mismatch — don't risk wrong case edits

        mask = gray < 150
        rows_any = np.where(mask.any(1))[0]
        if len(rows_any) == 0:
            return text
        cap_line, base_line = int(rows_any.min()), int(rows_any.max())
        full_h = max(base_line - cap_line + 1, 1)

        out = []
        for ch, s, e in runs:
            if ch.lower() not in _XHEIGHT_LETTERS:
                out.append(ch)
                continue
            x0 = int(s / n_slices * w)
            x1 = max(int(np.ceil(e / n_slices * w)), x0 + 1)
            sub = mask[:, max(0, x0):min(w, x1)]
            rows = np.where(sub.any(1))[0]
            if len(rows) == 0:
                out.append(ch)
                continue
            rel_top = (int(rows.min()) - cap_line) / full_h
            # Glyph reaching up to the cap line is upper-case; x-height is lower.
            out.append(ch.upper() if rel_top < 0.18 else ch.lower())
        return "".join(out)
    except Exception:
        return text


def _read_captcha(png_bytes):
    """Best text reading of a captcha PNG.

    Primary engine is ddddocr (a CNN trained for distorted captchas) with
    height-based case recovery; Tesseract multi-pass voting is the fallback.
    """
    ocr = _get_ddddocr()
    if ocr is not None:
        try:
            guess = _ddddocr_read(png_bytes, ocr)
            if guess:
                return guess
        except Exception:
            pass

    return _best_guess(_ocr_candidates(png_bytes))


def _captcha_ocr_available():
    """True if at least one OCR engine (ddddocr or Tesseract) is usable."""
    return _get_ddddocr() is not None or _tesseract_ok()


def _otsu(gray):
    """Otsu's threshold for a uint8 greyscale array."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = gray.size
    sum_total = np.dot(np.arange(256), hist)
    sum_b = w_b = 0.0
    best_var, thr = -1.0, 127
    for i in range(256):
        w_b += hist[i]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += i * hist[i]
        m_b = sum_b / w_b
        m_f = (sum_total - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best_var:
            best_var, thr = between, i
    return thr


def _remove_small_blobs(mask, min_area):
    """Drop connected components smaller than ``min_area`` (8-connected).

    Pure-NumPy flood fill (the captcha is tiny, so this is instant) — kills
    leftover noise specks without the stroke-breaking damage a median filter does.
    """
    h, w = mask.shape
    seen = np.zeros_like(mask)
    out = np.zeros_like(mask)
    neigh = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
    for sy, sx in zip(*np.nonzero(mask)):
        if seen[sy, sx]:
            continue
        comp = []
        dq = collections.deque([(sy, sx)])
        seen[sy, sx] = True
        while dq:
            y, x = dq.popleft()
            comp.append((y, x))
            for dy, dx in neigh:
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    dq.append((ny, nx))
        if len(comp) >= min_area:
            for y, x in comp:
                out[y, x] = True
    return out


def _ocr_candidates(png_bytes):
    """Run several preprocess + OCR passes and return all cleaned guesses."""
    try:
        gray = _base_gray(png_bytes)
    except Exception:
        return []

    thresholds = sorted({_otsu(gray), 130, 150})
    h, w = gray.shape
    results = []
    for thr in thresholds:
        for min_area in (0, 10):
            mask = gray < thr
            if min_area:
                mask = _remove_small_blobs(mask, min_area)
            img = Image.fromarray(np.where(mask, 0, 255).astype(np.uint8))
            img = img.resize((w * 4, h * 4), Image.LANCZOS)
            for psm in (7, 8):
                try:
                    txt = pytesseract.image_to_string(
                        img, config=f"--oem 3 --psm {psm} {_WHITELIST}"
                    )
                except Exception:
                    txt = ""
                clean = re.sub(r"[^A-Za-z0-9]", "", txt)
                if clean:
                    results.append(clean)
    return results


def _best_guess(candidates):
    """Majority-vote a final guess, biased toward the expected captcha length."""
    if not candidates:
        return None
    # Prefer 6-char reads (the real length), then nearby lengths.
    for length in (_CAPTCHA_LEN, _CAPTCHA_LEN - 1, _CAPTCHA_LEN + 1, 4):
        same = [c for c in candidates if len(c) == length]
        if same:
            return collections.Counter(same).most_common(1)[0][0]
    return collections.Counter(candidates).most_common(1)[0][0]


def _captcha_png_bytes(img):
    """Get the captcha image as PNG bytes.

    eTenders embeds the captcha as a base64 ``data:`` URI on #captchaImage, so we
    decode that directly. This is immune to Dark Reader colour inversion, page
    zoom and screenshot artefacts that would otherwise corrupt OCR. Falls back to
    an element screenshot only if the src isn't a data URI.
    """
    try:
        src = img.get_attribute("src") or ""
    except Exception:
        src = ""
    if src.startswith("data:image") and "," in src:
        try:
            b64 = re.sub(r"\s+", "", src.split(",", 1)[1])
            return base64.b64decode(b64)
        except Exception:
            pass
    try:
        return img.screenshot()
    except Exception:
        return None


def _tesseract_ok():
    """Return True if the tesseract binary is callable (cached)."""
    global _TESS_OK
    try:
        return _TESS_OK
    except NameError:
        pass
    try:
        pytesseract.get_tesseract_version()
        ok = True
    except Exception:
        ok = False
    globals()["_TESS_OK"] = ok
    return ok


def _captcha_scope(page):
    """Find the page/frame that actually contains a visible captcha image.

    The captcha sometimes lives in a child frame, so we search the main frame
    and every sub-frame. Returns the Frame to operate in, or None if there is
    no captcha right now.
    """
    for frame in [page] + list(page.frames):
        try:
            loc = frame.locator(SEL_CAPTCHA_IMG).first
            if loc.count() > 0 and loc.is_visible():
                return frame
        except Exception:
            continue
    return None


def _scope_vis(scope, selector):
    """Like _vis but bound to a specific page/frame scope."""
    try:
        loc = scope.locator(selector).first
        if loc.count() > 0 and loc.is_visible():
            return loc
    except Exception:
        pass
    return None


def _fill_captcha(field, value, logger):
    """Type `value` into the captcha box, trying several strategies and
    verifying via input_value() that it actually stuck. Returns True on success.
    """
    strategies = ("fill", "type", "js")
    for strat in strategies:
        try:
            if strat == "fill":
                field.fill("")
                field.fill(value)
            elif strat == "type":
                field.click()
                field.press("Control+A")
                field.press("Delete")
                field.type(value, delay=40)
            else:  # js: set value + fire input/change events
                field.evaluate(
                    "(el, v) => { el.value = v;"
                    " el.dispatchEvent(new Event('input', {bubbles: true}));"
                    " el.dispatchEvent(new Event('change', {bubbles: true})); }",
                    value,
                )
            current = (field.input_value() or "").strip()
            if current:
                if strat != "fill":
                    logger(f"      (filled via '{strat}' strategy)")
                return True
        except Exception as e:
            logger(f"      fill strategy '{strat}' failed: {e}")
            continue
    return False


def _refresh_captcha(scope, page):
    """Click the Refresh button to load a fresh captcha image, if present."""
    btn = _scope_vis(scope, SEL_CAPTCHA_REFRESH) or _scope_vis(page, SEL_CAPTCHA_REFRESH)
    if btn is not None:
        try:
            btn.click()
            page.wait_for_timeout(700)
        except Exception:
            pass


def _fill_captcha_once(page, logger, attempt):
    """OCR the current captcha and type it in (without submitting).

    Returns (status, submit_locator):
      status == "none"   -> no captcha present right now
      status == "noinput"-> captcha image but no input box found
      status == "retry"  -> OCR/fill failed; a fresh captcha was requested
      status == "filled" -> box now holds a guess; submit_locator may be clicked
    """
    scope = _captcha_scope(page)
    if scope is None:
        return "none", None

    img = scope.locator(SEL_CAPTCHA_IMG).first
    field = _scope_vis(scope, SEL_CAPTCHA_INPUT)
    if field is None:
        logger(f"   attempt {attempt}: captcha image visible but NO input box "
               f"matched ({SEL_CAPTCHA_INPUT!r}). Please share the input HTML.")
        return "noinput", None

    page.wait_for_timeout(300)
    png = _captcha_png_bytes(img)
    if not png:
        logger(f"   attempt {attempt}: could not read captcha image bytes.")
        return "retry", None

    guess = _read_captcha(png)
    if not guess:
        logger(f"   attempt {attempt}: OCR unreadable — refreshing captcha...")
        _refresh_captcha(scope, page)
        return "retry", None

    try:
        maxlen = int(field.get_attribute("maxlength") or 0)
    except Exception:
        maxlen = 0
    if maxlen > 0:
        guess = guess[:maxlen]

    if not _fill_captcha(field, guess, logger):
        logger(f"   attempt {attempt}: typed '{guess}' but the box stayed EMPTY "
               "(field not editable / detached). Refreshing and retrying...")
        _refresh_captcha(scope, page)
        return "retry", None

    logger(f"   attempt {attempt}: entered '{guess}' ✓")
    submit = _scope_vis(scope, SEL_CAPTCHA_SUBMIT) or _scope_vis(page, SEL_CAPTCHA_SUBMIT)
    return "filled", submit


def solve_captcha(page, logger, max_attempts=10, stop_check=None):
    """Detect the text CAPTCHA, OCR it, submit, and retry until it clears.

    `stop_check` is an optional callable; when it returns True (e.g. a download
    has already started) we stop and report success. Each wrong submit reloads a
    fresh captcha, so retries are effectively new attempts.
    """
    if _captcha_scope(page) is None:
        return True  # no captcha on this page

    if not _captcha_ocr_available():
        logger(" No CAPTCHA OCR engine available (ddddocr / tesseract). "
               "Install one: pip install ddddocr.")
        return False

    logger(" CAPTCHA detected — solving with OCR...")
    for attempt in range(1, max_attempts + 1):
        if stop_check and stop_check():
            return True
        if _captcha_scope(page) is None:
            logger(" CAPTCHA cleared.")
            return True

        status, submit = _fill_captcha_once(page, logger, attempt)
        if status == "none":
            return True
        if status == "noinput":
            return False
        if status == "retry":
            continue

        logger(f"   attempt {attempt}: submitting...")
        try:
            if submit is not None:
                submit.click()
            else:
                page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(800)

        if (stop_check and stop_check()) or _captcha_scope(page) is None:
            logger(f" CAPTCHA solved on attempt {attempt}.")
            return True
        logger(f"   attempt {attempt}: incorrect, a new CAPTCHA loaded — retrying.")

    logger(" Could not solve CAPTCHA after retries.")
    return False


def _solve_captcha_anywhere(page, logger, stop_check=None):
    """Solve a captcha on `page` or on any other page in the same context
    (covers captchas that open in a new tab/popup). Returns True if a captcha
    was found and handled (or none was present)."""
    pages = [page]
    try:
        pages += [p for p in page.context.pages if p is not page]
    except Exception:
        pass
    for p in pages:
        try:
            if _captcha_scope(p) is not None:
                return solve_captcha(p, logger, stop_check=stop_check)
        except Exception:
            continue
    return False


# --------------------------------------------------------------------------- #
# Scraping
# --------------------------------------------------------------------------- #
def extract_zip_to_docs(tender_dir):
    """Extract complete tender archives into <tender_dir>/documents/.

    If a previous run was interrupted midway through extraction, repair the
    incomplete folder rather than treating any non-empty folder as complete.
    """
    if not tender_dir or not os.path.isdir(tender_dir):
        return None
    docs_dir = os.path.join(tender_dir, "documents")
    try:
        zips = [
            os.path.join(tender_dir, name)
            for name in os.listdir(tender_dir)
            if name.lower().endswith(".zip") and verify_download_file(os.path.join(tender_dir, name))
        ]
    except OSError:
        return None

    if os.path.isdir(docs_dir) and os.listdir(docs_dir):
        if not zips:
            return docs_dir  # Older layout with extracted files only.
        expected_paths = []
        try:
            for zip_path in zips:
                with zipfile.ZipFile(zip_path, "r") as archive:
                    expected_paths.extend(
                        os.path.join(docs_dir, member.filename)
                        for member in archive.infolist()
                        if not member.is_dir()
                    )
            if expected_paths and all(verify_download_file(path) for path in expected_paths):
                return docs_dir
        except Exception:
            pass
        shutil.rmtree(docs_dir, ignore_errors=True)

    if not zips:
        return None

    os.makedirs(docs_dir, exist_ok=True)
    for zip_path in zips:
        try:
            with zipfile.ZipFile(zip_path, "r") as archive:
                archive.extractall(docs_dir)
        except Exception:
            pass
    return docs_dir if os.path.isdir(docs_dir) and os.listdir(docs_dir) else None


def migrate_extract_existing():
    """Extract zips for already-scraped tenders and repoint their pdf_url at the
    browsable documents folder. Idempotent — safe to run once per session."""
    try:
        conn = psycopg2.connect(**DB_CONFIG)
    except psycopg2.OperationalError:
        return
    cur = conn.cursor()
    try:
        cur.execute("SELECT tender_id, pdf_path FROM tenders WHERE pdf_path IS NOT NULL")
        rows = cur.fetchall()
    except psycopg2.Error:
        conn.rollback()
        cur.close()
        conn.close()
        return
    for tid, pdf_path in rows:
        docs_dir = extract_zip_to_docs(pdf_path)
        if docs_dir:
            cur.execute("UPDATE tenders SET pdf_url = %s WHERE tender_id = %s",
                        (build_pdf_url(docs_dir), tid))
    conn.commit()
    cur.close()
    conn.close()


def download_documents(page, tender_id, org_name, logger, base_dir=DOWNLOAD_DIR):
    """Download, verify, and retry tender documents using the existing click flow.

    CAPTCHA solving, returning to the triggering tender page, and normal link
    clicks remain unchanged. Each document link gets a bounded retry budget; a
    file is only counted after it has passed basic integrity checks.
    """
    safe_org = "".join(c for c in org_name if c.isalnum() or c in (' ', '_', '-')).strip()
    safe_id = "".join(c for c in tender_id if c.isalnum() or c in ('_', '-'))
    tender_dir = os.path.join(base_dir, safe_org, safe_id)
    os.makedirs(tender_dir, exist_ok=True)
    temp_dir = os.path.join(tender_dir, "temp_raw")
    os.makedirs(temp_dir, exist_ok=True)

    tender_url = page.url
    collected = []

    def _on_download(download):
        filepath = None
        try:
            suggested = download.suggested_filename or f"document_{len(collected) + 1}"
            name = os.path.basename(str(suggested).replace("\\", "/")).strip() or f"document_{len(collected) + 1}"
            filepath = os.path.join(temp_dir, name)
            # Preserve separate files if different links have the same filename.
            if filepath in collected or os.path.exists(filepath):
                stem, extension = os.path.splitext(name)
                suffix = 2
                while os.path.exists(os.path.join(temp_dir, f"{stem}_{suffix}{extension}")):
                    suffix += 1
                filepath = os.path.join(temp_dir, f"{stem}_{suffix}{extension}")
            download.save_as(filepath)
            if not verify_download_file(filepath):
                logger(f"    Download failed verification: {os.path.basename(filepath)}")
                try:
                    os.remove(filepath)
                except OSError:
                    pass
                return
            collected.append(filepath)
            logger(f"    verified and saved {os.path.basename(filepath)}")
        except Exception as e:
            logger(f"   download save/verification error: {e}")
            if filepath:
                try:
                    os.remove(filepath)
                except OSError:
                    pass

    context = page.context
    context.on("download", _on_download)
    try:
        zip_sel = "a[title='Download as zip file'], a:has(img[src*='zip'])"
        pdf_sel = "a:has-text('.pdf'), a[href$='.pdf']"
        try:
            use_zip = page.locator(zip_sel).first.count() > 0 and page.locator(zip_sel).first.is_visible()
        except Exception:
            use_zip = False

        if use_zip:
            logger(f"Downloading ZIP bundle for {tender_id} (captcha may appear)...")
            triggers = ["zip"]
        else:
            n_pdf = len(page.locator(pdf_sel).all())
            if n_pdf == 0:
                logger(f"No document links found for {tender_id}.")
                shutil.rmtree(temp_dir, ignore_errors=True)
                return 0, tender_dir, None
            logger(f"Downloading {n_pdf} document(s) for {tender_id} (captcha may appear)...")
            triggers = list(range(n_pdf))

        for idx, trig in enumerate(triggers):
            downloaded = False
            for attempt in range(1, MAX_DOWNLOAD_RETRIES + 1):
                before = len(collected)
                try:
                    # Return to the tender page so the link locators stay valid.
                    if page.url != tender_url:
                        page.goto(tender_url)
                        page.wait_for_load_state("networkidle")

                    link = (page.locator(zip_sel).first if trig == "zip"
                            else page.locator(pdf_sel).nth(trig))
                    try:
                        link.click(timeout=15000)
                    except Exception:
                        pass  # A download/navigation may interrupt the click.
                    page.wait_for_timeout(1500)

                    # The click may land on the CAPTCHA download gate.
                    captcha_handled = _solve_captcha_anywhere(
                        page, logger, stop_check=lambda: len(collected) > before
                    )

                    # If CAPTCHA solving cleared the gate without starting the
                    # download, return to the same tender and click the same link.
                    if captcha_handled and len(collected) == before:
                        if page.url != tender_url:
                            page.goto(tender_url)
                            page.wait_for_load_state("networkidle")
                        link = (page.locator(zip_sel).first if trig == "zip"
                                else page.locator(pdf_sel).nth(trig))
                        try:
                            link.click(timeout=15000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1500)
                        _solve_captcha_anywhere(
                            page, logger, stop_check=lambda: len(collected) > before
                        )

                    deadline = time.time() + 25
                    while len(collected) == before and time.time() < deadline:
                        _solve_captcha_anywhere(
                            page, logger, stop_check=lambda: len(collected) > before
                        )
                        page.wait_for_timeout(500)

                    if len(collected) > before:
                        downloaded = True
                        break
                    logger(
                        f"    Item {idx + 1}/{len(triggers)} did not produce a verified file "
                        f"(attempt {attempt}/{MAX_DOWNLOAD_RETRIES})."
                    )
                except Exception as e:
                    logger(
                        f"   item {idx + 1} attempt {attempt}/{MAX_DOWNLOAD_RETRIES} error: {e}"
                    )

            if not downloaded:
                logger(
                    f"    Item {idx + 1}/{len(triggers)} failed after "
                    f"{MAX_DOWNLOAD_RETRIES} attempts."
                )
            time.sleep(random.uniform(1.0, 2.0))

        if not collected:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return 0, tender_dir, None

        # Retain the existing on-disk layout: one ZIP archive plus extracted files.
        if len(collected) == 1 and collected[0].lower().endswith(".zip"):
            final_path = os.path.join(tender_dir, os.path.basename(collected[0]))
            os.replace(collected[0], final_path)
            if not verify_download_file(final_path):
                logger(f"    Final ZIP failed verification: {os.path.basename(final_path)}")
                try:
                    os.remove(final_path)
                except OSError:
                    pass
                shutil.rmtree(temp_dir, ignore_errors=True)
                return 0, tender_dir, None
            save_document_to_db(tender_id, os.path.basename(final_path), final_path)
        else:
            zip_filename = f"{safe_id}_documents.zip"
            zip_path = os.path.join(tender_dir, zip_filename)
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
                for file_path in collected:
                    zipf.write(file_path, os.path.basename(file_path))
            if not verify_download_file(zip_path):
                logger(f"    Bundled ZIP failed verification for {tender_id}.")
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
                shutil.rmtree(temp_dir, ignore_errors=True)
                return 0, tender_dir, None
            save_document_to_db(tender_id, zip_filename, zip_path)

        shutil.rmtree(temp_dir, ignore_errors=True)
        docs_dir = extract_zip_to_docs(tender_dir)
        if not verify_tender_download(tender_dir):
            logger(f"    Final tender files failed verification for {tender_id}.")
            return 0, tender_dir, None
        return len(collected), tender_dir, build_pdf_url(docs_dir or tender_dir)

    except Exception as e:
        logger(f"Download failed for {tender_id}: {e}")
        shutil.rmtree(temp_dir, ignore_errors=True)
        return 0, tender_dir, None
    finally:
        try:
            context.remove_listener("download", _on_download)
        except Exception:
            pass


def scrape_tender_page(page):
    def get_value(label):
        try:
            loc = page.locator(f"xpath=//td[contains(normalize-space(.), '{label}')]/following-sibling::td[1]")
            return loc.first.inner_text().strip()
        except:
            return "N/A"

    return {
        "tender_id": get_value("Tender ID"),
        "reference_number": get_value("Tender Reference Number"),
        "organisation_chain": get_value("Organisation Chain"),
        "tender_type": get_value("Tender Type"),
        "tender_category": get_value("Tender Category"),
        "emd_amount": get_value("EMD Amount in"),
        "title": get_value("Title"),
        "published_date": get_value("Published Date"),
        "bid_submission_end_date": get_value("Bid Submission End Date"),
        "bid_opening_date": get_value("Bid Opening Date")
    }


def run_scraper(logger_func, stop_event=None):
    def stopped():
        return stop_event is not None and stop_event.is_set()

    init_db()
    existing_id_by_key = load_tender_identity_map()
    existing_tenders = set(existing_id_by_key)
    completed_tenders = reconcile_existing_downloads(logger_func)
    known_source_urls = load_source_url_map()
    total_new_tenders = 0
    attempted_this_run = set()

    with sync_playwright() as p:
        # Keep the existing visible browser workflow so CAPTCHA prompts remain
        # available to the user during both manual and scheduled checks.
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(
            accept_downloads=True,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"
        )
        main_page = context.new_page()

        try:
            main_page.goto("https://etenders.gov.in/eprocure/app?page=FrontEndTendersByOrganisation&service=page")
            main_page.wait_for_load_state("networkidle")

            org_links = main_page.locator("table.list_table td a").all_inner_texts()
            org_names = list(dict.fromkeys(name.strip() for name in org_links if name.strip()))

            for org in org_names:
                if stopped():
                    logger_func(" Stop requested — halting before next organisation.")
                    break
                logger_func(f"Processing: {org}")
                try:
                    main_page.goto("https://etenders.gov.in/eprocure/app?page=FrontEndTendersByOrganisation&service=page")
                    main_page.locator(f"a:has-text('{org}')").first.click()
                    main_page.wait_for_load_state("networkidle")

                    has_next_page = True
                    seen_hrefs_for_org = set()
                    while has_next_page:
                        if stopped():
                            break
                        links = main_page.locator("table tr td:nth-child(5) a").all()
                        hrefs = [
                            link.get_attribute("href") for link in links
                            if "Title" not in link.inner_text() and link.get_attribute("href")
                        ]

                        for href in hrefs:
                            if stopped():
                                break
                            full_url = f"https://etenders.gov.in{href}" if href.startswith("/") else href
                            source_key = normalize_source_url(full_url)
                            if source_key in seen_hrefs_for_org:
                                continue
                            seen_hrefs_for_org.add(source_key)

                            # On repeat scans, avoid reopening detail pages that
                            # already have a verified download. New URLs and any
                            # pending/failed downloads are still inspected.
                            cached_tender_id = known_source_urls.get(source_key)
                            if cached_tender_id and normalize_tender_id(cached_tender_id) in completed_tenders:
                                continue

                            detail_page = None
                            try:
                                detail_page = context.new_page()
                                detail_page.goto(full_url)
                                detail_page.wait_for_load_state("networkidle")

                                # Preserve the current CAPTCHA-solving flow.
                                if not solve_captcha(detail_page, logger_func):
                                    logger_func("    CAPTCHA was not solved; this tender will be revisited on the next run.")
                                    continue

                                tender_data = scrape_tender_page(detail_page)
                                scraped_id = tender_data["tender_id"]
                                if scraped_id == "N/A" or not normalize_tender_id(scraped_id):
                                    logger_func("    No Tender ID found on this page (captcha unsolved or unexpected layout).")
                                    continue

                                identity_key = normalize_tender_id(scraped_id)
                                # Reuse the existing database ID if only casing or
                                # whitespace differs, so files and records stay linked.
                                t_id = existing_id_by_key.get(identity_key, str(scraped_id).strip())
                                tender_data["tender_id"] = t_id
                                tender_data["source_url"] = full_url

                                # Older records lack source_url. Visit them once to
                                # backfill it, then skip the already verified download.
                                if identity_key in completed_tenders or identity_key in attempted_this_run:
                                    if source_key not in known_source_urls:
                                        save_detailed_tenders([tender_data])
                                        known_source_urls[source_key] = t_id
                                    continue

                                is_new_tender = identity_key not in existing_tenders
                                safe_org = "".join(
                                    c for c in org if c.isalnum() or c in (' ', '_', '-')
                                ).strip()
                                safe_id = "".join(c for c in t_id if c.isalnum() or c in ('_', '-'))
                                expected_tender_dir = os.path.join(DOWNLOAD_DIR, safe_org, safe_id)
                                tender_data["pdf_path"] = expected_tender_dir
                                tender_data["pdf_url"] = None

                                # Insert metadata before download. Upserts refresh
                                # metadata/source URL without resetting download state.
                                inserted_count = save_detailed_tenders([tender_data])
                                existing_tenders.add(identity_key)
                                existing_id_by_key.setdefault(identity_key, t_id)
                                known_source_urls[source_key] = t_id

                                if inserted_count:
                                    total_new_tenders += inserted_count
                                    logger_func(f" NEW TENDER DETECTED: {t_id} — {tender_data.get('title', 'Untitled')}")
                                else:
                                    logger_func(f"   Resuming or refreshing tender {t_id}.")

                                set_tender_download_state(
                                    t_id, "downloading", tender_dir=expected_tender_dir,
                                    pdf_url=None, error=None, increment_attempt=True
                                )
                                count, tender_dir, pdf_url = download_documents(
                                    detail_page, t_id, org, logger_func
                                )

                                if count > 0 and verify_tender_download(tender_dir):
                                    set_tender_download_state(
                                        t_id, "downloaded", tender_dir=tender_dir,
                                        pdf_url=pdf_url, error=None
                                    )
                                    completed_tenders.add(identity_key)
                                    logger_func(f"    Verified {count} downloaded file(s) for tender {t_id}.")
                                else:
                                    failure = f"No verified documents after {MAX_DOWNLOAD_RETRIES} attempt(s); will retry on the next run."
                                    set_tender_download_state(
                                        t_id, "failed", tender_dir=tender_dir,
                                        pdf_url=None, error=failure
                                    )
                                    logger_func(f"    {failure}")
                                attempted_this_run.add(identity_key)

                            except Exception as e:
                                logger_func(f"   tender page error: {e}")
                            finally:
                                if detail_page is not None:
                                    try:
                                        if not detail_page.is_closed():
                                            detail_page.close()
                                    except Exception:
                                        pass
                                time.sleep(2)

                        if stopped():
                            break

                        next_button = main_page.locator("a:has-text('Next')").first
                        if next_button.is_visible():
                            next_button.click()
                            main_page.wait_for_load_state("networkidle")
                            time.sleep(2)
                        else:
                            has_next_page = False
                except Exception as e:
                    logger_func(f"   organisation processing error for {org}: {e}")
                    time.sleep(3)
                    continue
        finally:
            try:
                browser.close()
            except Exception:
                pass

    return total_new_tenders


# --------------------------------------------------------------------------- #
# Background scraper controller (Start / Stop from the browser)
# --------------------------------------------------------------------------- #
class ScraperController:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._logs = collections.deque(maxlen=500)
        self._lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._active = False
        self._auto_enabled = False
        self._auto_interval_minutes = 60
        self._next_auto_run_ts = None
        self._scheduler_wakeup = threading.Event()
        self._shutdown = threading.Event()
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._scheduler_thread.start()
        self.last_result = None
        self.last_finished_at = None
        self.last_error = None

    @property
    def auto_enabled(self):
        with self._state_lock:
            return self._auto_enabled

    @property
    def auto_interval_minutes(self):
        with self._state_lock:
            return self._auto_interval_minutes

    @property
    def next_auto_run_at(self):
        with self._state_lock:
            stamp = self._next_auto_run_ts
        return datetime.fromtimestamp(stamp) if stamp else None

    def configure_auto_detection(self, enabled, interval_minutes=60):
        interval_minutes = max(15, int(interval_minutes))
        enabled = bool(enabled)
        with self._state_lock:
            was_enabled = self._auto_enabled
            old_interval = self._auto_interval_minutes
            self._auto_enabled = enabled
            self._auto_interval_minutes = interval_minutes
            if not enabled:
                self._next_auto_run_ts = None
            elif not was_enabled:
                # Run a first scan immediately when the feature is enabled.
                self._next_auto_run_ts = time.time()
            elif old_interval != interval_minutes:
                self._next_auto_run_ts = time.time() + interval_minutes * 60
        self._scheduler_wakeup.set()

    def _scheduler_loop(self):
        while not self._shutdown.is_set():
            self._scheduler_wakeup.wait(timeout=1.0)
            self._scheduler_wakeup.clear()
            with self._state_lock:
                enabled = self._auto_enabled
                due_at = self._next_auto_run_ts
            if not enabled or due_at is None or time.time() < due_at:
                continue
            if self.is_running():
                continue
            with self._state_lock:
                # Claim the scheduled start so only this thread can trigger it.
                if not self._auto_enabled or self._next_auto_run_ts != due_at:
                    continue
                self._next_auto_run_ts = None
            if not self.start(automatic=True):
                with self._state_lock:
                    if self._auto_enabled and self._next_auto_run_ts is None:
                        self._next_auto_run_ts = time.time() + 60

    def log(self, msg):
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{stamp}] {msg}")

    def get_logs(self):
        with self._lock:
            return list(self._logs)

    def is_running(self):
        with self._state_lock:
            return self._active

    def start(self, automatic=False):
        with self._state_lock:
            if self._active:
                return False
            self._stop.clear()
            self._active = True
            self._thread = threading.Thread(
                target=self._run, args=(bool(automatic),), daemon=True
            )
            worker = self._thread
        if not automatic:
            with self._lock:
                self._logs.clear()
        self.log(" Scheduled new-tender detection started." if automatic else " Scraper started.")
        worker.start()
        return True

    def stop(self):
        if self.is_running():
            self._stop.set()
            self.log(" Stop requested — finishing the current item, then shutting down...")

    def _run(self, automatic=False):
        trigger_source = "automatic" if automatic else "manual"
        run_id = None
        new_count = 0
        status = "failed"
        error_message = None
        try:
            init_db()
            try:
                run_id = start_scrape_run(trigger_source)
            except Exception as db_exc:
                self.log(f" Could not write scan history: {db_exc}")

            new_count = run_scraper(self.log, self._stop)
            self.last_result = new_count
            status = "stopped" if self._stop.is_set() else "completed"
            if self._stop.is_set():
                self.log(f" Stopped. Added {new_count} new tender(s) before stopping.")
            else:
                self.log(f" Scraping complete. Added {new_count} new tender(s).")
        except Exception as exc:
            error_message = str(exc)
            self.last_error = error_message
            self.log(f" Scraper crashed: {exc}")
        finally:
            if run_id is not None:
                try:
                    finish_scrape_run(run_id, status, new_count, error_message)
                except Exception as exc:
                    self.log(f" Could not update scan history: {exc}")
            with self._state_lock:
                self._active = False
                self.last_finished_at = datetime.now()
                if self._auto_enabled:
                    self._next_auto_run_ts = time.time() + self._auto_interval_minutes * 60
                else:
                    self._next_auto_run_ts = None
            self._scheduler_wakeup.set()


@st.cache_resource
def get_controller():
    return ScraperController()


# --------------------------------------------------------------------------- #
# UI
# --------------------------------------------------------------------------- #
start_file_server()
try:
    init_db()
except Exception:
    pass

# Reconcile legacy and interrupted downloads once per Streamlit session. This
# prevents intact older files from being mistaken for pending downloads.
if not st.session_state.get("_download_state_reconciled"):
    try:
        reconcile_existing_downloads()
    except Exception:
        pass
    st.session_state["_download_state_reconciled"] = True

# Auto-delete tenders whose bid submission window has closed.
try:
    auto_removed = cleanup_expired_tenders()
except Exception:
    auto_removed = 0

# One-time per session: extract zips of already-scraped tenders so their "Open"
# links show the individual documents.
if not st.session_state.get("_extracted_existing"):
    try:
        migrate_extract_existing()
    except Exception:
        pass
    st.session_state["_extracted_existing"] = True

controller = get_controller()

st.title(" CPPP Data Command Center")

with st.sidebar:
    st.header("Scraper Controls")

    st.subheader("Automatic New-Tender Detection")
    if "auto_detection_enabled" not in st.session_state:
        st.session_state["auto_detection_enabled"] = controller.auto_enabled
    if "auto_detection_interval" not in st.session_state:
        st.session_state["auto_detection_interval"] = controller.auto_interval_minutes
    auto_enabled = st.checkbox(
        "Enable automatic checks",
        key="auto_detection_enabled",
        help="Starts a scan immediately, then checks for new tenders again after each selected interval.",
    )
    interval_options = [15, 30, 60, 120, 240, 360]
    # The widget key is initialized through Session State above, so do not also
    # pass a default index. Streamlit warns when both mechanisms set its value.
    if st.session_state["auto_detection_interval"] not in interval_options:
        st.session_state["auto_detection_interval"] = 60
    interval = st.selectbox(
        "Check interval",
        options=interval_options,
        format_func=lambda minutes: f"Every {minutes} minutes",
        key="auto_detection_interval",
    )
    controller.configure_auto_detection(auto_enabled, interval)
    if controller.auto_enabled:
        next_run = controller.next_auto_run_at
        if next_run:
            st.caption(f"Next automatic scan: {next_run.strftime('%Y-%m-%d %H:%M:%S')}")
        st.caption("The browser stays visible for CAPTCHA handling. Automatic checks run while the Streamlit process remains running.")
    else:
        st.caption("Automatic checks are off. Use Start to run a scan manually.")

    try:
        latest_runs = load_recent_scrape_runs(1)
        if not latest_runs.empty:
            last_run = latest_runs.iloc[0]
            st.caption(
                f"Last scan: {last_run['status']} · {int(last_run['new_tender_count'])} new · "
                f"{str(last_run['trigger_source'])}"
            )
    except Exception:
        pass

    running = controller.is_running()
    col_start, col_stop = st.columns(2)
    with col_start:
        if st.button(" Start", width="stretch", disabled=running):
            controller.start()
            st.rerun()
    with col_stop:
        if st.button(" Stop", width="stretch", disabled=not running):
            controller.stop()
            st.rerun()

    st.caption(f"Status: {' Running' if running else ' Idle'}")

    st.markdown("---")
    st.subheader("Maintenance")
    if st.button(" Purge expired tenders now", width="stretch"):
        removed = cleanup_expired_tenders()
        st.success(f"Removed {removed} expired tender(s).")
    st.caption(f"Auto-purge runs on every refresh (removed {auto_removed} this load).")

    st.markdown("---")
    st.subheader("Live Console")
    logs = controller.get_logs()
    display_text = "\n".join(logs[-25:]) if logs else "Idle. Press Start to begin."
    st.code(display_text, language="text")

# --- Tender deletion helpers ------------------------------------------------ #
def clear_download_directory(root_dir):
    """Remove every item inside the download root, preserving the root itself."""
    root = os.path.realpath(root_dir)
    if not os.path.isdir(root):
        return

    failed_items = []
    # Remove top-level organization folders as whole trees, including all nested
    # tender folders/documents. Files and symlinks directly under the root are
    # removed too. The configured download root itself is never removed.
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.remove(entry.path)
            except OSError as exc:
                failed_items.append(f"{entry.name}: {exc}")

    if failed_items:
        details = "; ".join(failed_items[:10])
        if len(failed_items) > 10:
            details += f"; and {len(failed_items) - 10} more item(s)"
        raise OSError(
            "Tender database records were deleted, but some saved files/folders "
            f"could not be removed from {root}: {details}"
        )


def delete_tender_records(tender_ids=None):
    """Delete tender rows and associated local files.

    If tender_ids is None, clear all tender/document records and every item
    inside DOWNLOAD_DIR, including organization folders with orphaned files.
    For selected tenders, filesystem deletion is restricted to paths inside
    DOWNLOAD_DIR.
    """
    root = os.path.realpath(DOWNLOAD_DIR)
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    folders_to_remove = set()
    deleted_count = 0
    try:
        if tender_ids is None:
            cur.execute("SELECT tender_id FROM tenders")
            tender_rows = cur.fetchall()
        else:
            ids = list(dict.fromkeys(str(tid) for tid in tender_ids))
            if not ids:
                conn.rollback()
                return 0
            cur.execute(
                "SELECT tender_id, pdf_path FROM tenders WHERE tender_id = ANY(%s)",
                (ids,),
            )
            tender_rows = cur.fetchall()
            cur.execute(
                "SELECT tender_id, file_path FROM tender_documents WHERE tender_id = ANY(%s)",
                (ids,),
            )
            document_rows = cur.fetchall()

            for _tid, path in tender_rows:
                if path:
                    folders_to_remove.add(os.path.realpath(path))
            for _tid, path in document_rows:
                if path:
                    # The saved documents are kept inside each tender's directory.
                    folders_to_remove.add(os.path.realpath(os.path.dirname(path)))

        if tender_ids is None:
            cur.execute("DELETE FROM tender_documents")
            cur.execute("DELETE FROM tenders")
            deleted_count = len(tender_rows)
        else:
            ids = list(dict.fromkeys(str(tid) for tid in tender_ids))
            cur.execute("DELETE FROM tender_documents WHERE tender_id = ANY(%s)", (ids,))
            cur.execute("DELETE FROM tenders WHERE tender_id = ANY(%s)", (ids,))
            deleted_count = cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    if tender_ids is None:
        # Don't rely on database paths here: folders may remain even when a
        # tender/document row is missing. Empty the full download root directly.
        clear_download_directory(root)
    else:
        # Remove only selected tender folders located below the configured root.
        # Process outer folders first and skip children already covered by a parent.
        safe_folders = []
        for folder in sorted(folders_to_remove, key=len):
            try:
                if os.path.commonpath([root, folder]) != root or folder == root:
                    continue
            except (ValueError, OSError):
                continue
            if any(folder == parent or folder.startswith(parent + os.sep) for parent in safe_folders):
                continue
            safe_folders.append(folder)
        for folder in safe_folders:
            if os.path.isdir(folder) and not os.path.islink(folder):
                shutil.rmtree(folder, ignore_errors=True)
            elif os.path.isfile(folder) or os.path.islink(folder):
                try:
                    os.remove(folder)
                except OSError:
                    pass
    return deleted_count


def _normalized_metadata(value):
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    if text.casefold() in {"", "n/a", "na", "none", "null", "-", "--"}:
        return ""
    return re.sub(r"[^0-9a-z]+", " ", text.casefold()).strip()


def find_tender_duplicate_candidates(frame):
    """Return possible duplicate tenders for review; never delete them automatically."""
    if frame is None or frame.empty or "tender_id" not in frame.columns:
        return pd.DataFrame()

    reasons = collections.defaultdict(set)
    id_groups = collections.defaultdict(list)
    metadata_groups = collections.defaultdict(list)
    for index, row in frame.iterrows():
        id_key = normalize_tender_id(row.get("tender_id"))
        if id_key:
            id_groups[id_key].append(index)

        reference = _normalized_metadata(row.get("reference_number"))
        organisation = _normalized_metadata(row.get("organisation_chain"))
        title = _normalized_metadata(row.get("title"))
        if reference and organisation and title:
            metadata_groups[(reference, organisation, title)].append(index)

    for indices in id_groups.values():
        if len(indices) > 1:
            for index in indices:
                reasons[index].add("Same normalized tender ID")
    for indices in metadata_groups.values():
        if len(indices) > 1:
            for index in indices:
                reasons[index].add("Same reference, organization and title")

    if not reasons:
        return pd.DataFrame()
    rows = frame.loc[list(reasons.keys()), [c for c in [
        "tender_id", "reference_number", "organisation_chain", "title", "published_date",
        "first_seen_at", "download_status", "pdf_path"
    ] if c in frame.columns]].copy()
    rows["duplicate_match"] = ["; ".join(sorted(reasons[index])) for index in rows.index]
    return rows.reset_index(drop=True)


# --- Dashboard ------------------------------------------------------------- #
try:
    pwd = f":{DB_CONFIG['password']}" if DB_CONFIG['password'] else ""
    db_uri = f"postgresql+psycopg2://{DB_CONFIG['user']}{pwd}@{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['dbname']}"
    engine = create_engine(db_uri)
    df = pd.read_sql("SELECT * FROM tenders ORDER BY published_date DESC;", engine)
except Exception as e:
    df = pd.DataFrame()
    if 'relation "tenders" does not exist' in str(e):
        init_db()

if not df.empty:
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("Total Scraped", len(df))
    col2.metric("Organizations", df['organisation_chain'].nunique())
    col3.metric("Tender Types", df['tender_type'].nunique())
    if "download_status" in df.columns:
        needs_attention = df["download_status"].fillna("pending").isin(
            ["pending", "downloading", "failed"]
        ).sum()
    else:
        needs_attention = 0
    col4.metric("Downloads to Retry", int(needs_attention))
    try:
        recent_new_count = count_recent_tenders(24)
    except Exception:
        recent_new_count = 0
    col5.metric("New in Last 24h", int(recent_new_count))

    st.markdown("---")

    search_query = st.text_input(" Search Database (Title, ID, or Reference)")
    org_list = ["All"] + sorted(df['organisation_chain'].dropna().unique().tolist())
    selected_org = st.selectbox(" Filter by Organization", org_list)

    filtered_df = df.copy()

    if search_query:
        search_mask = (
            filtered_df['title'].str.contains(search_query, case=False, na=False) |
            filtered_df['tender_id'].str.contains(search_query, case=False, na=False) |
            filtered_df['reference_number'].str.contains(search_query, case=False, na=False)
        )
        filtered_df = filtered_df[search_mask]

    if selected_org != "All":
        filtered_df = filtered_df[filtered_df['organisation_chain'] == selected_org]

    display_columns = [c for c in [
        "tender_id", "reference_number", "published_date", "title",
        "organisation_chain", "emd_amount", "tender_type",
        "bid_submission_end_date", "first_seen_at", "download_status", "pdf_url"
    ] if c in filtered_df.columns]

    st.dataframe(
        filtered_df[display_columns],
        width="stretch",
        hide_index=True,
        column_config={
            "tender_id": "Tender ID",
            "reference_number": "Reference No.",
            "published_date": "Published",
            "title": "Title",
            "organisation_chain": "Organization",
            "emd_amount": "EMD Amount",
            "tender_type": "Tender Type",
            "bid_submission_end_date": "Bid Submission End Date",
            "first_seen_at": st.column_config.DatetimeColumn("First Detected", format="YYYY-MM-DD HH:mm"),
            "download_status": st.column_config.TextColumn("Download Status"),
            "pdf_url": st.column_config.LinkColumn("PDFs", display_text=" Open"),
        },
    )

    with st.expander(" Recently detected tenders (last 7 days)"):
        if "first_seen_at" in df.columns:
            first_seen = pd.to_datetime(df["first_seen_at"], errors="coerce", utc=True)
            recent_cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=7)
            recent_df = df.loc[first_seen >= recent_cutoff].copy()
            if recent_df.empty:
                st.info("No newly detected tenders in the last 7 days.")
            else:
                recent_df["first_seen_at"] = first_seen.loc[recent_df.index]
                recent_cols = [c for c in [
                    "first_seen_at", "tender_id", "reference_number", "title",
                    "organisation_chain", "download_status"
                ] if c in recent_df.columns]
                st.dataframe(recent_df[recent_cols].sort_values("first_seen_at", ascending=False),
                             width="stretch", hide_index=True)

    with st.expander(" Potential duplicate tenders — review before deleting"):
        possible_duplicates = find_tender_duplicate_candidates(df)
        if possible_duplicates.empty:
            st.success("No likely duplicate tender rows detected.")
        else:
            st.warning("These rows look similar based on normalized ID or reference + organization + title. They are not deleted or merged automatically.")
            st.dataframe(possible_duplicates, width="stretch", hide_index=True)

    with st.expander(" Exact duplicate downloaded archives (SHA-256)"):
        st.caption("Matching SHA-256 hashes mean the archive contents are byte-for-byte identical. Files are retained; nothing is deleted automatically.")
        if st.button("Calculate hashes for existing archives (up to 500)", key="hash_existing_archives"):
            try:
                with st.spinner("Calculating SHA-256 hashes for existing saved archives..."):
                    hash_result = backfill_missing_document_hashes(500)
                st.success(
                    f"Hashed {hash_result['hashed']} archive(s). "
                    f"Missing files: {hash_result['missing']}; read errors: {hash_result['failed']}; "
                    f"archives still needing hashes: {hash_result['remaining']}."
                )
            except Exception as exc:
                st.error(f"Could not calculate archive hashes: {exc}")
        try:
            duplicate_archives = load_duplicate_document_hashes()
        except Exception as exc:
            duplicate_archives = pd.DataFrame()
            st.warning(f"Could not check archive hashes: {exc}")
        if duplicate_archives.empty:
            st.info("No identical archive hashes are currently recorded. Use the button above to include archives saved before this update.")
        else:
            st.dataframe(duplicate_archives, width="stretch", hide_index=True)

    # --- Manage Tender Data: delete individual, multiple, or all tenders ---
    st.markdown("---")
    st.subheader(" Manage Tender Data")
    st.caption("Deleting a tender also removes its linked document records and locally saved tender folder.")

    tender_options = {
        f"{row['tender_id']} — {str(row.get('title') or 'Untitled tender')[:90]}": str(row['tender_id'])
        for _, row in df.iterrows()
    }
    option_labels = list(tender_options.keys())

    delete_tab_one, delete_tab_many, delete_tab_all = st.tabs([
        "Delete individual", "Delete multiple", "Delete all"
    ])

    with delete_tab_one:
        one_label = st.selectbox(
            "Choose a tender to delete", option_labels, key="delete_one_tender"
        )
        st.warning("This permanently deletes the selected tender and its locally saved files.")
        if st.button("Delete this tender", type="primary", key="delete_one_button"):
            try:
                removed = delete_tender_records([tender_options[one_label]])
                st.success(f"Deleted {removed} tender entry/entries and associated local data.")
                st.rerun()
            except Exception as e:
                st.error(f"Could not delete tender: {e}")

    with delete_tab_many:
        many_labels = st.multiselect(
            "Choose one or more tenders", option_labels, key="delete_many_tenders"
        )
        st.caption(f"Selected: {len(many_labels)} tender(s)")
        if st.button(
            "Delete selected tenders", type="primary", key="delete_many_button",
            disabled=not many_labels,
        ):
            try:
                selected_ids = [tender_options[label] for label in many_labels]
                removed = delete_tender_records(selected_ids)
                st.success(f"Deleted {removed} tender entry/entries and associated local data.")
                st.rerun()
            except Exception as e:
                st.error(f"Could not delete selected tenders: {e}")

    with delete_tab_all:
        st.warning("This permanently deletes ALL tender entries, document records, and tender folders under tender_downloads.")
        confirm_all = st.checkbox(
            "I understand this will delete all tender data", key="confirm_delete_all_tenders"
        )
        if st.button(
            "Delete ALL tender data", type="primary", key="delete_all_tenders_button",
            disabled=not confirm_all,
        ):
            try:
                removed = delete_tender_records(None)
                st.success(f"Deleted all tender data ({removed} tender entries).")
                st.rerun()
            except Exception as e:
                st.error(f"Could not delete all tender data: {e}")
else:
    st.info("The database is currently empty. Click ' Start' in the sidebar to begin building your database.")

# While the scraper runs, refresh the page so the console + table stay live
# and the Stop button remains responsive.
if controller.is_running():
    time.sleep(2)
    st.rerun()
elif controller.auto_enabled:
    time.sleep(10)
    st.rerun()
