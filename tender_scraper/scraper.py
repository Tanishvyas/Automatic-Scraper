"""Playwright scraping of the procurement portal and document downloads."""

import os
import time
import zipfile
import shutil
import random
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright

from . import portal
from .captcha import _captcha_scope, _solve_captcha_anywhere
from .config import DOWNLOAD_DIR, HEADLESS, TENDER_DELAY
from .db import (
    init_db,
    load_tender_identity_map,
    normalize_tender_id,
    save_detailed_tenders,
    save_document_to_db,
)
from .downloads import (
    MAX_DOWNLOAD_RETRIES,
    extract_zip_to_docs,
    reconcile_existing_downloads,
    set_tender_download_state,
    verify_download_file,
    verify_tender_download,
)
from .file_server import build_pdf_url

MAX_SEARCH_RECOVERIES = 3


def _pause_between_tenders():
    """Pause longer each time the portal shows its view-limit popup (up to 4x)."""
    factor = min(1 + portal.limit_popups, 4)
    return random.uniform(TENDER_DELAY, TENDER_DELAY * 1.5) * factor
NO_DOCUMENTS = -1  # download_documents() result when the portal offers no files yet


def _captcha_on_any_page(page):
    try:
        pages = [page] + [p for p in page.context.pages if p is not page]
    except Exception:
        pages = [page]
    return any(_captcha_scope(p) is not None for p in pages)


def _close_portal_dialogs(page):
    """Close a CAPTCHA or message dialog left open so the next click works."""
    from .captcha import close_captcha_dialog
    close_captcha_dialog(page)
    try:
        dialog = page.locator(".v-overlay--active .v-card, [role='dialog']").first
        if dialog.count() and dialog.is_visible():
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
    except Exception:
        pass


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

    collected = []
    started = []

    def _on_download(download):
        started.append(download)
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
        zip_sel = ("span.zip-main-text, a[title='Download as zip file'], "
                   "a:has(img[src*='zip'])")
        pdf_sel = "span.doc-name, a:has-text('.pdf'), a[href$='.pdf']"

        if portal.documents_unavailable(page, zip_sel, pdf_sel):
            logger(f"    No documents published yet for {tender_id}; will check again next scan.")
            shutil.rmtree(temp_dir, ignore_errors=True)
            return NO_DOCUMENTS, tender_dir, None

        try:
            use_zip = page.locator(zip_sel).first.count() > 0 and page.locator(zip_sel).first.is_visible()
        except Exception:
            use_zip = False

        if use_zip:
            logger(f"Downloading ZIP bundle for {tender_id} (captcha may appear)...")
            triggers = ["zip"]
        else:
            n_pdf = len(page.locator(pdf_sel).all())
            logger(f"Downloading {n_pdf} document(s) for {tender_id} (captcha may appear)...")
            triggers = list(range(n_pdf))

        def _on_details_page():
            # The portal is a single-page app: reloading the tender's URL would
            # lose it, so only carry on while its details are still on screen.
            try:
                return page.locator(zip_sel if use_zip else pdf_sel).first.is_visible()
            except Exception:
                return False

        for idx, trig in enumerate(triggers):
            downloaded = False
            for attempt in range(1, MAX_DOWNLOAD_RETRIES + 1):
                before = len(collected)
                try:
                    if not _on_details_page():
                        logger("    The tender page closed; skipping its remaining downloads.")
                        break

                    link = (page.locator(zip_sel).first if trig == "zip"
                            else page.locator(pdf_sel).nth(trig))
                    try:
                        link.click(timeout=15000)
                    except Exception:
                        pass  # A download/navigation may interrupt the click.
                    page.wait_for_timeout(1500)

                    # The click may open the CAPTCHA download dialog.
                    captcha_seen = _captcha_on_any_page(page)
                    captcha_handled = _solve_captcha_anywhere(
                        page, logger, stop_check=lambda: len(collected) > before
                    )

                    # If CAPTCHA solving cleared the gate without starting the
                    # download, click the same link once more.
                    if captcha_handled and len(collected) == before and _on_details_page():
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
                    _close_portal_dialogs(page)

                    # No CAPTCHA and no file on the first click: the portal has
                    # downloads switched off for this tender, so don't keep trying.
                    if attempt == 1 and not captcha_seen and not started:
                        page.wait_for_timeout(5000)
                        if not started and not _captcha_on_any_page(page):
                            logger(f"    Download is not enabled for {tender_id} yet; will check again next scan.")
                            shutil.rmtree(temp_dir, ignore_errors=True)
                            return NO_DOCUMENTS, tender_dir, None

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


def run_scraper(logger_func, stop_event=None, settings=None):
    """Scan the portals with Advanced Search and save new tenders.

    ``settings`` picks what to scan: {"portals": [...], "types": [...],
    "categories": [...], "products": [...]} using the names in portal.py.
    Empty lists mean the defaults (etenders, Open Tender, any category).
    """
    def stopped():
        return stop_event is not None and stop_event.is_set()

    settings = settings or {}
    portal_names = [p for p in settings.get("portals") or [] if p in portal.PORTALS] or [next(iter(portal.PORTALS))]
    plan = portal.search_plan(settings.get("types") or [], settings.get("categories") or [],
                              settings.get("products") or [])

    init_db()
    existing_id_by_key = load_tender_identity_map()
    existing_tenders = set(existing_id_by_key)
    completed_tenders = reconcile_existing_downloads(logger_func)
    total_new_tenders = 0
    attempted_this_run = set()

    with sync_playwright() as p:
        # Headless by default: CAPTCHAs are solved by OCR, so no window is
        # needed. Set SCRAPER_HEADLESS=false in .env to watch or step in.
        browser = p.chromium.launch(headless=HEADLESS)
        context = browser.new_context(
            accept_downloads=True,
            viewport={"width": 1440, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"
        )
        page = context.new_page()
        try:
            for portal_name in portal_names:
                portal_url = portal.PORTALS[portal_name]
                for tender_type, category, product in plan:
                    if stopped():
                        logger_func(" Stop requested — halting before the next search.")
                        return total_new_tenders
                    label = " / ".join(x for x in (portal_name, tender_type, category, product) if x)
                    logger_func(f"Searching: {label}")
                    seen_in_search = set()
                    total = None
                    # If the results list is lost (the site reloads or a tender
                    # page won't close), search again and carry on where it was.
                    for recovery in range(MAX_SEARCH_RECOVERIES + 1):
                        if stopped():
                            break
                        try:
                            total = portal.run_search(page, portal_url, tender_type, category, product, logger_func)
                        except Exception as exc:
                            logger_func(f"   search failed: {exc}")
                            break
                        if recovery == 0:
                            logger_func(f"   {total} tender(s) found.")
                        if not total:
                            break
                        portal.set_page_size(page)
                        try:
                            while not stopped():
                                for tender_id, org in portal.result_rows(page):
                                    if stopped():
                                        break
                                    key = normalize_tender_id(tender_id)
                                    if key in seen_in_search:
                                        continue
                                    seen_in_search.add(key)
                                    # Known tenders with verified files need no visit.
                                    if key in completed_tenders or key in attempted_this_run:
                                        continue
                                    total_new_tenders += _process_tender(
                                        page, tender_id, logger_func, existing_id_by_key,
                                        existing_tenders, completed_tenders, attempted_this_run,
                                    )
                                if stopped() or not portal.next_page(page, logger_func):
                                    break
                                time.sleep(1)
                            break
                        except Exception as exc:
                            if recovery < MAX_SEARCH_RECOVERIES:
                                logger_func(f"   lost the results list ({exc}); searching again to continue...")
                            else:
                                logger_func(f"   search stopped early: {exc}")
                    if total is None:
                        continue
                    logger_func(f"   checked {len(seen_in_search)} of {total} tender(s) in this search.")
        finally:
            try:
                browser.close()
            except Exception:
                pass

    return total_new_tenders


def _process_tender(page, tender_id, logger_func, existing_id_by_key, existing_tenders,
                    completed_tenders, attempted_this_run):
    """Open one tender, save it, download its files, return to the results.

    Returns 1 when the tender was new to the database, else 0.
    """
    identity_key = normalize_tender_id(tender_id)
    new_count = 0
    opened = False
    try:
        portal.open_tender(page, tender_id, logger_func)
        opened = True
        pairs = portal.read_tender_details(page)
        tender_data = portal.details_to_record(pairs)
        scraped_id = tender_data["tender_id"]
        if scraped_id == "N/A" or normalize_tender_id(scraped_id) != identity_key:
            logger_func(f"    Opened the wrong tender or no Tender ID for {tender_id}; skipping.")
            return 0

        t_id = existing_id_by_key.get(identity_key, str(scraped_id).strip())
        tender_data["tender_id"] = t_id
        tender_data["source_url"] = None
        org = (tender_data.get("organisation_chain") or "Unknown").split("||")[0].strip()
        safe_org = "".join(c for c in org if c.isalnum() or c in (' ', '_', '-')).strip()
        safe_id = "".join(c for c in t_id if c.isalnum() or c in ('_', '-'))
        expected_tender_dir = os.path.join(DOWNLOAD_DIR, safe_org, safe_id)
        tender_data["pdf_path"] = expected_tender_dir
        tender_data["pdf_url"] = None

        inserted_count = save_detailed_tenders([tender_data])
        existing_tenders.add(identity_key)
        existing_id_by_key.setdefault(identity_key, t_id)
        if inserted_count:
            new_count = inserted_count
            logger_func(f" NEW TENDER DETECTED: {t_id} — {tender_data.get('title', 'Untitled')}")
        else:
            logger_func(f"   Resuming or refreshing tender {t_id}.")

        opens_at = portal.documents_open_at(pairs)
        if opens_at and opens_at > datetime.now(timezone.utc):
            message = f"Documents open for download at {opens_at:%d-%b-%Y %I:%M %p}; checked again on the next scan."
            logger_func(f"    {message}")
            set_tender_download_state(t_id, "no_documents", tender_dir=None, pdf_url=None, error=message)
            attempted_this_run.add(identity_key)
            return new_count

        set_tender_download_state(
            t_id, "downloading", tender_dir=expected_tender_dir,
            pdf_url=None, error=None, increment_attempt=True
        )
        count, tender_dir, pdf_url = download_documents(page, t_id, org, logger_func, base_dir=DOWNLOAD_DIR)
        if count == NO_DOCUMENTS:
            set_tender_download_state(
                t_id, "no_documents", tender_dir=None, pdf_url=None,
                error="The portal has not published documents yet; checked again on the next scan.",
            )
        elif count > 0 and verify_tender_download(tender_dir):
            set_tender_download_state(t_id, "downloaded", tender_dir=tender_dir, pdf_url=pdf_url, error=None)
            completed_tenders.add(identity_key)
            logger_func(f"    Verified {count} downloaded file(s) for tender {t_id}.")
        else:
            failure = f"No verified documents after {MAX_DOWNLOAD_RETRIES} attempt(s); will retry on the next run."
            set_tender_download_state(t_id, "failed", tender_dir=tender_dir, pdf_url=None, error=failure)
            logger_func(f"    {failure}")
        attempted_this_run.add(identity_key)
    except Exception as exc:
        logger_func(f"   tender page error for {tender_id}: {exc}")
    finally:
        if opened:
            try:
                portal.back_to_results(page, logger_func)
            except Exception as exc:
                logger_func(f"   could not return to the results list: {exc}")
                raise
        time.sleep(_pause_between_tenders())
    return new_count
