"""Verifying, reconciling and extracting downloaded tender archives."""

import os
import zipfile
import shutil
import collections

import psycopg2

from .config import DB_CONFIG
from .db import normalize_tender_id
from .file_server import build_pdf_url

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
