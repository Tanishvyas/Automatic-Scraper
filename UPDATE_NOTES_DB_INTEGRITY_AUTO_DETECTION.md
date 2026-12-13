# Tender Scraper Update: Database Integrity and Automatic Detection

## Database integrity and duplicate detection

- Adds `source_url`, `first_seen_at`, and `last_seen_at` fields to tender rows.
- Normalizes Tender IDs for comparison, including casing and whitespace differences, while preserving the existing ID for display and file paths.
- Enforces one document metadata row per tender and adds a foreign key from `tender_documents.tender_id` to `tenders.tender_id` with `ON DELETE CASCADE`.
- Repairs orphaned/duplicate legacy document metadata before adding the constraints.
- Calculates SHA-256 and file size for each newly saved verified archive. The dashboard also has a button to hash existing saved archives in batches of up to 500.
- Shows possible metadata duplicates and duplicate archive hashes in the dashboard for review. Records and files are not automatically merged or deleted because similar tender metadata can represent legitimate separate tenders.
- Keeps scan history in the `scraper_runs` PostgreSQL table.

## Automatic detection of new tenders

- In the Streamlit sidebar, enable **Automatic checks** and choose an interval (15 minutes to 6 hours).
- Enabling it triggers an initial scan; later scans are scheduled after the previous scan finishes.
- Known tender detail URLs whose downloads are verified are skipped during later checks. New URLs and failed/pending downloads are still inspected.
- The dashboard shows the number of tenders detected in the last 24 hours, recently detected tenders, the next scheduled scan, and recent scan status.
- The scraper's Chromium window remains visible so the existing CAPTCHA interaction continues to work. If the portal presents a CAPTCHA, user interaction may still be required.
- Automatic checks run only while the Streamlit Python process remains running. Stop the Streamlit process to stop automatic monitoring.

## Install / upgrade

1. Back up your project folder and PostgreSQL database.
2. Replace the existing `Scraper1/str.py` with the updated file, or extract the full updated project ZIP.
3. Restart Streamlit. The app applies additive schema migrations at startup; no manual SQL migration is needed.
4. Enable automatic checks in the dashboard sidebar when you are ready.

No new Python dependencies were added. Existing tender records and saved files are preserved; migration cleanup only removes invalid/orphaned duplicate *document metadata rows* where the current schema expects one archive record per tender.
