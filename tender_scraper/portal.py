"""Driving the redesigned (Dec 2026) NIC eProcurement portals.

Both etenders.gov.in and eprocure.gov.in moved to a single-page app. Tender
pages no longer have their own URLs, so the scraper works like a person:

1. Open Advanced Search, pick Tender Type / Tender Category / Product
   Category, solve the CAPTCHA and press Search.
2. Read the results table (60 per page), click "View" on each tender,
   read its details, download its documents, then go Back.

Everything that depends on the page layout lives here, so a future redesign
only needs changes in this file.
"""

import re
import time

from . import captcha as _captcha
from .captcha import SEL_CAPTCHA_INPUT, _captcha_ocr_available, _fill_captcha_once

PORTALS = {
    "etenders.gov.in (CPSEs)": "https://etenders.gov.in/#/TenderSearch",
    "eprocure.gov.in (Central Govt)": "https://eprocure.gov.in/nggepnic/#/TenderSearch",
}
TENDER_TYPES = ["Open Tender", "Limited Tender"]
TENDER_CATEGORIES = ["Goods", "Services", "Works"]
# As listed on the Advanced Search form on 14 Dec 2026.
PRODUCT_CATEGORIES = [
    "Agricultural or Forestry", "AMC/ Maintenance Contracts", "Civil Works",
    "Civil Works - Buildings", "Civil Works - Highways", "Civil Works - Others",
    "Civil Works - Roads", "Civil Works - Water Works", "Computer- H/W",
    "Construction Works", "Consultancy", "Consumables (Hospital / Lab)",
    "Consumables- Raw materials", "Electrical Works", "Electronic Components And Devices",
    "Electronics Equipment", "Equipments (Hospital / Lab)", "Fire & Safety",
    "Furniture/ Fixture", "Handicrafts", "Hiring of Vehicles", "Information Technology",
    "Info. Tech. Services", "Laboratory and scientific equipment", "Land/Building",
    "Machineries/ Mechanical Engg Items", "Machinery and Machining Tools",
    "Manpower Supply", "Mechanical Tools and Equipment", "Medical Equipments/Waste",
    "Metal Fabrication", "Metals - Ferrous", "Miscellaneous Goods",
    "Miscellaneous Services", "Miscellaneous Works", "OFC Laying Works", "Oil/Gas",
    "Power/Energy Projects/Products", "Repair and Maintenance Services",
    "Support/Maintenance Service", "Surveillance Equipments",
    "Survey and Investigation services", "Transportation Services",
    "Tubulars-Regular Casings",
]

RESULT_ROWS = "table tbody tr"
COUNTER_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s*of\s*(\d+)")
TENDER_ID_RE = re.compile(r"\[([^\[\]]+)\]\s*$")


def search_plan(types, categories, products):
    """Every (type, category, product) search to run. Empty lists mean "any"."""
    types = list(types) or TENDER_TYPES[:1]
    categories = list(categories) or [None]
    products = list(products) or [None]
    return [(t, c, p) for t in types for c in categories for p in products]


def parse_counter(text):
    """'61 - 120 of 1451' -> (61, 120, 1451), or None."""
    match = COUNTER_RE.search(text or "")
    return tuple(int(x) for x in match.groups()) if match else None


def parse_row_tender_id(title_cell_text):
    """The tender ID is the last [bracketed] part of the title cell."""
    match = TENDER_ID_RE.search((title_cell_text or "").strip())
    return match.group(1).strip() if match else None


# --------------------------------------------------------------------------- #
# Page helpers
# --------------------------------------------------------------------------- #
def _field_for_label(page, label):
    return page.locator(
        f"xpath=//label[normalize-space(.)='{label}']/ancestor::div[contains(@class,'v-col')][1]"
    ).locator(".v-field").first


def _choose(page, label, option):
    """Pick ``option`` in the Vuetify dropdown labelled ``label``."""
    _field_for_label(page, label).click()
    menu = page.locator(".v-overlay--active .v-list-item")
    menu.filter(has_text=re.compile(rf"^\s*{re.escape(option)}\s*$")).first.click(timeout=10000)
    page.wait_for_timeout(300)


def _counter(page):
    # <p class="pr-2"><span>11 - 20</span> of <span>1451</span></p>, followed
    # by the first / previous / next / last buttons.
    return page.locator("p").filter(has_text=COUNTER_RE).last


def _counter_text(page):
    try:
        return _counter(page).inner_text(timeout=1000)
    except Exception:
        return ""


def _no_records(page):
    try:
        return page.get_by_text("No Record Found").first.is_visible()
    except Exception:
        return False


LIMIT_RETRY_WAIT_MS = 20000
limit_popups = 0  # View-limit popups seen; the scraper slows down after each.


def _quiet(_msg):
    pass


def clear_limit_popup(page, logger=_quiet):
    """Answer the portal's "Maximum limit reached" CAPTCHA popup, if open.

    After a number of page views the portal asks for a CAPTCHA before it
    carries on. The click that triggered it is lost, so callers repeat it.
    Returns True if a popup was there.
    """
    if _captcha._captcha_dialog(page) is None:
        return False
    global limit_popups
    limit_popups += 1
    logger("   The portal asked for a CAPTCHA to continue (view limit); solving it and slowing down...")
    if not _captcha.solve_captcha(page, logger):
        # Don't stop the scan: close the popup, wait, and let the caller
        # repeat its click, which brings up a fresh popup.
        _captcha.close_captcha_dialog(page)
        logger(f"   could not answer it this time; waiting {LIMIT_RETRY_WAIT_MS // 1000}s before trying again.")
        page.wait_for_timeout(LIMIT_RETRY_WAIT_MS)
        return True
    page.wait_for_timeout(1000)
    return True


def run_search(page, portal_url, tender_type, category, product, logger, max_attempts=8):
    """Fill Advanced Search and submit it. Returns the total result count."""
    page.goto(portal_url)
    page.wait_for_load_state("networkidle")
    page.locator(SEL_CAPTCHA_INPUT).first.wait_for(timeout=30000)

    _choose(page, "Tender Type", tender_type)
    if category:
        _choose(page, "Tender Category", category)
    if product:
        _choose(page, "Product Category", product)

    if not _captcha_ocr_available():
        raise RuntimeError("No CAPTCHA OCR engine available. Install one: pip install ddddocr")

    for attempt in range(1, max_attempts + 1):
        clear_limit_popup(page, logger)
        status, _ = _fill_captcha_once(page, logger, attempt)
        if status != "filled":
            continue
        page.get_by_role("button", name="Search", exact=True).first.click()
        deadline = time.time() + 12
        while time.time() < deadline:
            counter = parse_counter(_counter_text(page))
            if counter:
                _captcha.record_captcha_result(True)
                return counter[2]
            if clear_limit_popup(page, logger):
                break  # The search was swallowed by the popup; search again.
            page.wait_for_timeout(500)
        if not _no_records(page):
            _captcha.record_captcha_result(False)
        logger(f"   search attempt {attempt}: no results shown (wrong CAPTCHA or no tenders), retrying...")
        _captcha._refresh_captcha(page, page)
    if _no_records(page):
        return 0
    raise RuntimeError("Advanced Search did not return results after several CAPTCHA attempts.")


def set_page_size(page, size="60"):
    """Show the most rows per page so fewer pages are needed."""
    try:
        field = page.locator(
            "xpath=//*[contains(normalize-space(text()),'Items Per Page')]/following::div[contains(@class,'v-field')][1]"
        ).first
        field.click()
        page.locator(".v-overlay--active .v-list-item").filter(
            has_text=re.compile(rf"^\s*{size}\s*$")
        ).first.click(timeout=5000)
        page.wait_for_timeout(1500)
    except Exception:
        pass  # Keep the default page size.


def result_rows(page):
    """[(tender_id, row_text)] for the results currently on screen."""
    rows = []
    for row in page.locator(RESULT_ROWS).all():
        cells = row.locator("td")
        if cells.count() < 6:
            continue
        tender_id = parse_row_tender_id(cells.nth(4).inner_text())
        if tender_id:
            rows.append((tender_id, cells.nth(5).inner_text().strip()))
    return rows


def open_tender(page, tender_id, logger=_quiet):
    """Click View on the row for ``tender_id`` and wait for its details."""
    for attempt in range(3):
        clear_limit_popup(page, logger)
        row = page.locator(RESULT_ROWS).filter(has_text=f"[{tender_id}]").first
        row.locator("td").last.locator("span, button, i").first.click()
        if _wait_for(page, lambda: page.get_by_text("Tender Details").first.is_visible(), 20, logger):
            break
    else:
        raise RuntimeError(f"Tender {tender_id} did not open.")
    try:
        page.get_by_role("button", name="Expand All").first.click(timeout=5000)
        page.wait_for_timeout(800)
    except Exception:
        pass


def _wait_for(page, check, seconds, logger):
    """Poll ``check`` for up to ``seconds``. Returns False early if the
    view-limit popup appeared (it has then been answered)."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if check():
                return True
        except Exception:
            pass
        if clear_limit_popup(page, logger):
            return False
        page.wait_for_timeout(400)
    return False


_DETAIL_JS = """() => {
  const pairs = {};
  document.querySelectorAll('td.bg-grey-lighten-4').forEach(td => {
    const next = td.nextElementSibling;
    if (next) pairs[td.textContent.trim()] = next.textContent.trim();
  });
  document.querySelectorAll('span.text-tertiary').forEach(span => {
    const label = span.textContent.replace(/:\\s*$/, '').trim();
    const box = span.parentElement && span.parentElement.nextElementSibling;
    if (label && box && !(label in pairs)) pairs[label] = box.textContent.trim();
  });
  return pairs;
}"""


def read_tender_details(page):
    """All label/value pairs on the tender details page."""
    return page.evaluate(_DETAIL_JS)


def details_to_record(pairs):
    """Map the portal's labels to the tenders table columns."""
    def get(*labels):
        for label in labels:
            value = pairs.get(label)
            if value not in (None, ""):
                return value
        return "N/A"

    return {
        "tender_id": get("Tender ID"),
        "reference_number": get("Tender Reference Number"),
        "organisation_chain": get("Organisation Chain"),
        "tender_type": get("Tender Type"),
        "tender_category": get("Tender Category"),
        "emd_amount": get("EMD Amount in ₹", "EMD Amount in"),
        "title": get("Tender Title", "Title"),
        "published_date": get("Published Date"),
        "bid_submission_end_date": get("Bid Submission End Date"),
        "bid_opening_date": get("Bid Opening Date"),
        "product_category": get("Product Category"),
        "tender_value": get("Tender Value in ₹"),
        "location": get("Location"),
        "pincode": get("Pincode"),
        "work_description": get("Work Description"),
    }


def documents_unavailable(page, zip_sel, pdf_sel):
    """True when the details page offers nothing to download yet.

    New tenders often appear before their documents are enabled: the
    download link is missing, greyed out, or replaced by a message.
    """
    for selector in (zip_sel, pdf_sel):
        link = page.locator(selector).first
        try:
            if not (link.count() and link.is_visible()):
                continue
            disabled = link.evaluate("""el => {
                const box = el.closest('a, button, .v-btn, div') || el;
                const off = n => n && (n.disabled || n.getAttribute('aria-disabled') === 'true' ||
                    /(^|\\s)(v-btn--)?disabled(\\s|$)/.test(n.className || '') ||
                    getComputedStyle(n).pointerEvents === 'none');
                return off(el) || off(box);
            }""")
            if not disabled:
                return False
        except Exception:
            continue
    return True


PORTAL_TZ = "Asia/Kolkata"


def documents_open_at(pairs):
    """When the portal starts allowing downloads, as an aware datetime, or None.

    Newly published tenders show a "Document Download / Sale Start Date"
    a little in the future; until then the download does nothing.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    raw = (pairs.get("Document Download / Sale Start Date") or "").strip()
    try:
        return datetime.strptime(raw, "%d-%b-%Y %I:%M %p").replace(tzinfo=ZoneInfo(PORTAL_TZ))
    except ValueError:
        return None


def back_to_results(page, logger=_quiet):
    """Return from a tender to the results list."""
    rows_visible = lambda: page.locator(RESULT_ROWS).first.is_visible()
    for attempt in range(3):
        clear_limit_popup(page, logger)
        if rows_visible() and "TenderInfoDetails" not in page.url:
            return
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        if "TenderInfoDetails" in page.url:
            page.go_back()
            page.wait_for_load_state("networkidle")
        if _wait_for(page, rows_visible, 10 if attempt == 0 else 20, logger):
            return
    raise RuntimeError("Could not get back to the results list.")


def next_page(page, logger=_quiet):
    """Go to the next results page. Returns False on the last page."""
    clear_limit_popup(page, logger)
    before = parse_counter(_counter_text(page))
    if not before or before[1] >= before[2]:
        return False
    buttons = _counter(page).locator("xpath=following-sibling::button")
    clicked = False
    # Order after the counter: first, previous, next, last.
    if buttons.count() >= 3:
        try:
            buttons.nth(2).click()
            clicked = True
        except Exception:
            clicked = False
    if not clicked:
        return False
    for attempt in range(2):
        if attempt:
            buttons.nth(2).click()  # The popup swallowed the first click.
        changed = lambda: (parse_counter(_counter_text(page)) or before)[0] != before[0]
        if _wait_for(page, changed, 15, logger):
            return True
    return False
