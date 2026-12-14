"""PostgreSQL schema, tender records, scan history and archive hashes."""

import os
import urllib.parse

import streamlit as st
import pandas as pd
import psycopg2

from .config import DB_CONFIG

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

        # Search and categorization fields, filled in by tender_scraper.enrich.
        # The portal's text values stay untouched; these are derived copies.
        # Extra fields shown on the redesigned portal's tender page.
        for column in ("product_category", "tender_value", "location", "pincode", "work_description"):
            cur.execute(f"ALTER TABLE tenders ADD COLUMN IF NOT EXISTS {column} TEXT")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS emd_value NUMERIC")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS published_at TIMESTAMP")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS closes_at TIMESTAMP")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS sector VARCHAR")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS sector_source VARCHAR")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS embedding REAL[]")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS embedding_model VARCHAR")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenders_sector ON tenders (sector)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tenders_closes_at ON tenders (closes_at)")
        # Key facts read from the tender's documents (facts.py).
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS facts JSONB")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS facts_summary TEXT")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS facts_status VARCHAR")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS facts_model VARCHAR")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS facts_at TIMESTAMPTZ")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS min_turnover NUMERIC")
        cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS completion_months NUMERIC")
        # Saved searches and the tenders each one has matched (alerts.py).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS saved_searches (
                id SERIAL PRIMARY KEY,
                name VARCHAR NOT NULL,
                query TEXT NOT NULL DEFAULT '',
                filters JSONB NOT NULL DEFAULT '{}'::jsonb,
                email VARCHAR,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_checked_at TIMESTAMPTZ
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS saved_search_hits (
                search_id INTEGER NOT NULL REFERENCES saved_searches(id) ON DELETE CASCADE,
                tender_id VARCHAR NOT NULL,
                matched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                seen BOOLEAN NOT NULL DEFAULT FALSE,
                emailed BOOLEAN NOT NULL DEFAULT FALSE,
                PRIMARY KEY (search_id, tender_id)
            )
        """)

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
            source_url, product_category, tender_value, location, pincode,
            work_description, first_seen_at, last_seen_at
        ) VALUES (
            %(tender_id)s, %(reference_number)s, %(organisation_chain)s, %(tender_type)s,
            %(tender_category)s, %(emd_amount)s, %(title)s, %(published_date)s,
            %(bid_submission_end_date)s, %(bid_opening_date)s, %(pdf_path)s, %(pdf_url)s,
            %(source_url)s, %(product_category)s, %(tender_value)s, %(location)s, %(pincode)s,
            %(work_description)s, NOW(), NOW()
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
            product_category = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), product_category),
            tender_value = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), tender_value),
            location = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), location),
            pincode = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), pincode),
            work_description = COALESCE(NULLIF(NULLIF(%s, ''), 'N/A'), work_description),
            last_seen_at = NOW()
        WHERE tender_id = %s
    """
    try:
        for tender in new_tenders:
            tender.setdefault("pdf_path", None)
            tender.setdefault("pdf_url", None)
            tender.setdefault("source_url", None)
            for extra in ("product_category", "tender_value", "location", "pincode", "work_description"):
                tender.setdefault(extra, None)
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
                    tender.get("product_category"),
                    tender.get("tender_value"),
                    tender.get("location"),
                    tender.get("pincode"),
                    tender.get("work_description"),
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
                            tender.get("bid_opening_date"), tender.get("source_url"),
                            tender.get("product_category"), tender.get("tender_value"),
                            tender.get("location"), tender.get("pincode"),
                            tender.get("work_description"), existing[0],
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
