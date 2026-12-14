"""Playwright scraping of the procurement portal and document downloads."""

import os
import time
import zipfile
import shutil
import random

from playwright.sync_api import sync_playwright

from .captcha import _solve_captcha_anywhere, solve_captcha
from .config import DOWNLOAD_DIR, HEADLESS
from .db import (
    init_db,
    load_source_url_map,
    load_tender_identity_map,
    normalize_source_url,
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
        # Headless by default: CAPTCHAs are solved by OCR, so no window is
        # needed. Set SCRAPER_HEADLESS=false in .env to watch or step in.
        browser = p.chromium.launch(headless=HEADLESS)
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
            if not org_names:
                # The portal moved to a new site in Dec 2026; without this the
                # scan "completes" in seconds with 0 tenders and no warning.
                raise RuntimeError(
                    "Could not find the organisation list on the portal. "
                    "The 'Tenders by Organisation' page may have changed or expired."
                )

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
