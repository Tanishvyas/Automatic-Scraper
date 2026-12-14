"""Key facts from each tender's documents, read by Claude.

The portal's details page gives dates, EMD and value. What a supplier really
needs to know before bidding (who is eligible, the turnover and experience
asked for, how long the work takes, which documents to submit) is only in
the PDFs. ``refresh_facts`` reads the text of each downloaded tender's
documents and asks Claude for those facts, then stores them on the tender:

- ``facts``: the full structured answer (JSON)
- ``facts_summary``: one searchable paragraph
- ``min_turnover`` (rupees) and ``completion_months`` for the dashboard filters

Scanned PDFs (images only) have no text, so they are marked ``no_text``.
"""

import json
import os
import re
from typing import List, Optional

import psycopg2
import psycopg2.extras

from .config import DB_CONFIG
from . import sectors

# Text sent to Claude per tender. 60,000 characters is about 15,000 tokens,
# roughly 6 US cents per tender on Claude Opus 5.5 (less on Haiku).
MAX_TEXT_CHARS = int(os.getenv("TENDER_FACTS_MAX_CHARS", "60000"))
# Tenders read per run, so one scan never runs up a large bill by surprise.
FACTS_PER_RUN = int(os.getenv("TENDER_FACTS_PER_RUN", "25"))
MAX_PAGES_PER_FILE = 80
TEXT_EXTENSIONS = (".pdf", ".txt", ".htm", ".html")


# --------------------------------------------------------------------------- #
# Reading the documents
# --------------------------------------------------------------------------- #
def _pdf_text(path):
    from pypdf import PdfReader

    reader = PdfReader(path)
    pages = []
    for page in reader.pages[:MAX_PAGES_PER_FILE]:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            continue
    return "\n".join(pages)


def _file_text(path):
    lower = path.lower()
    try:
        if lower.endswith(".pdf"):
            return _pdf_text(path)
        with open(path, "rb") as handle:
            raw = handle.read(MAX_TEXT_CHARS * 2).decode("utf-8", "ignore")
        if lower.endswith((".htm", ".html")):
            raw = re.sub(r"<[^>]+>", " ", raw)
        return raw
    except Exception:
        return ""


def _priority(path):
    """Read the notice first, then the main tender document, then the rest."""
    name = os.path.basename(path).lower()
    if "notice" in name or "nit" in name:
        return 0
    if "tender" in name or "rfp" in name or "bid" in name:
        return 1
    if "corrigendum" in name or "addendum" in name:
        return 2
    return 3


def document_files(tender_dir):
    """Readable documents saved for a tender (extracted folder first)."""
    if not tender_dir or not os.path.isdir(tender_dir):
        return []
    found = []
    for root, _dirs, names in os.walk(tender_dir):
        if "temp_raw" in root.split(os.sep):
            continue
        for name in names:
            if name.lower().endswith(TEXT_EXTENSIONS):
                found.append(os.path.join(root, name))
    return sorted(found, key=lambda p: (_priority(p), p))


def document_text(tender_dir, max_chars=MAX_TEXT_CHARS):
    """Text of the tender's documents, most important first, capped at
    ``max_chars``. Each file is labelled so Claude knows where text came from."""
    parts, used = [], 0
    for path in document_files(tender_dir):
        text = re.sub(r"[ \t]+", " ", _file_text(path))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if len(text) < 40:
            continue
        room = max_chars - used
        if room <= 200:
            break
        chunk = f"=== {os.path.basename(path)} ===\n{text[:room]}"
        parts.append(chunk)
        used += len(chunk)
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- #
# Asking Claude
# --------------------------------------------------------------------------- #
_SYSTEM_PROMPT = (
    "You read Indian government tender documents (NIT, RFP, bid documents from the "
    "CPPP eProcurement portal) for small and mid-sized suppliers deciding whether to "
    "bid. Pull out the facts they need, quoting amounts, periods and conditions as the "
    "documents state them. Use only what the documents say: leave a field empty or "
    "null when it is not stated, and never guess. Convert amounts in lakh or crore to "
    "rupees for the numeric fields (1 lakh = 100,000; 1 crore = 10,000,000). Keep each "
    "text field short and plain."
)


def _facts_model():
    from pydantic import BaseModel, Field

    class TenderFacts(BaseModel):
        summary: str = Field(description="Two or three sentences: what is to be supplied, built or done, and where.")
        scope_items: List[str] = Field(description="Main deliverables or work items, up to 8.")
        work_location: str = Field(description="Site or delivery location, empty if not stated.")
        completion_period: str = Field(description="Time allowed to complete, as stated, e.g. '12 months'.")
        completion_months: Optional[float] = Field(description="The completion period in months, or null.")
        min_annual_turnover: str = Field(description="Minimum average annual turnover asked for, as stated.")
        min_turnover_rupees: Optional[float] = Field(description="That turnover in rupees, or null.")
        similar_work_experience: str = Field(description="Past similar work the bidder must have done, as stated.")
        other_eligibility: List[str] = Field(description="Other eligibility conditions (registration, licences, net worth, solvency, class of contractor...).")
        required_documents: List[str] = Field(description="Documents the bidder must upload or submit.")
        emd_exemption: str = Field(description="Who is exempt from EMD (e.g. MSE, NSIC, startups), empty if not stated.")
        performance_security: str = Field(description="Performance security or security deposit, as stated.")
        payment_terms: str = Field(description="How and when the contractor is paid, briefly.")
        pre_bid_meeting: str = Field(description="Date, time and place of the pre-bid meeting, empty if none.")
        bid_validity: str = Field(description="How long bids must stay valid.")
        joint_venture_allowed: Optional[bool] = Field(description="Whether joint ventures or consortiums may bid, null if not stated.")
        notable_conditions: List[str] = Field(description="Unusual or risky conditions a bidder should notice (penalties, liquidated damages, site visit required, local content, etc.), up to 6.")
        contact: str = Field(description="Officer name, phone or email for queries, empty if not stated.")

    return TenderFacts


def llm_facts(tender, text, model=None):
    """Ask Claude for the facts of one tender. Returns a dict."""
    import anthropic

    model = model or os.getenv("TENDER_LLM_MODEL", "claude-opus-5-5")
    extra = {}
    if "haiku" not in model:
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    header = (
        f"Tender ID: {tender.get('tender_id')}\n"
        f"Title: {tender.get('title') or ''}\n"
        f"Organisation: {tender.get('organisation_chain') or ''}\n"
        f"Portal category: {tender.get('tender_category') or ''}; "
        f"product category: {tender.get('product_category') or ''}\n\n"
        "Documents:\n"
    )
    client = anthropic.Anthropic()
    response = client.beta.messages.parse(
        model=model,
        max_tokens=8000,
        system=_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": header + text}],
        output_format=_facts_model(),
        **extra,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise RuntimeError(f"Claude did not read this tender (stop reason: {response.stop_reason}).")
    return response.parsed_output.model_dump(), getattr(response, "model", model)


def facts_summary(facts):
    """One paragraph of the facts for keyword search and the table."""
    if not facts:
        return ""
    bits = [facts.get("summary") or ""]
    for label, key in (
        ("Turnover", "min_annual_turnover"),
        ("Experience", "similar_work_experience"),
        ("Completion", "completion_period"),
        ("Location", "work_location"),
        ("EMD exemption", "emd_exemption"),
    ):
        if facts.get(key):
            bits.append(f"{label}: {facts[key]}")
    if facts.get("other_eligibility"):
        bits.append("Eligibility: " + "; ".join(facts["other_eligibility"]))
    return " | ".join(b.strip() for b in bits if b and b.strip())


# --------------------------------------------------------------------------- #
# Database step
# --------------------------------------------------------------------------- #
def _store(cur, tender_id, status, facts=None, model=None):
    facts = facts or None
    cur.execute("""
        UPDATE tenders
           SET facts = %s, facts_summary = %s, facts_status = %s, facts_model = %s,
               facts_at = NOW(), min_turnover = %s, completion_months = %s
         WHERE tender_id = %s
    """, (
        json.dumps(facts) if facts else None,
        facts_summary(facts) or None,
        status,
        model,
        (facts or {}).get("min_turnover_rupees"),
        (facts or {}).get("completion_months"),
        tender_id,
    ))


def refresh_facts(logger=None, limit=FACTS_PER_RUN, extract=None):
    """Read facts for downloaded tenders that have none yet.

    ``extract(tender, text)`` defaults to Claude; tests pass a stub. Returns
    {"read": n, "no_text": n, "failed": n}.
    """
    counts = {"read": 0, "no_text": 0, "failed": 0}
    if extract is None:
        if not sectors.llm_available():
            return counts
        extract = llm_facts
    conn = psycopg2.connect(**DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute("""
            SELECT tender_id, title, organisation_chain, tender_category, product_category, pdf_path
              FROM tenders
             WHERE download_status = 'downloaded' AND facts_status IS NULL
             ORDER BY closes_at DESC NULLS LAST, first_seen_at DESC
             LIMIT %s
        """, (limit,))
        rows = cur.fetchall()
        for row in rows:
            text = document_text(row.get("pdf_path"))
            if len(text) < 200:
                _store(cur, row["tender_id"], "no_text")
                counts["no_text"] += 1
                continue
            try:
                facts, model = extract(row, text)
                _store(cur, row["tender_id"], "done", facts, model)
                counts["read"] += 1
            except Exception as exc:
                counts["failed"] += 1
                if logger:
                    logger(f"   could not read facts for {row['tender_id']}: {exc}")
                if counts["failed"] >= 3 and not counts["read"]:
                    break  # Probably a credential or network problem; try again later.
    finally:
        cur.close()
        conn.close()
    return counts


def reset_facts(status=None):
    """Clear stored facts so they are read again (all, or one status)."""
    conn = psycopg2.connect(**DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    try:
        if status:
            cur.execute("UPDATE tenders SET facts_status = NULL WHERE facts_status = %s", (status,))
        else:
            cur.execute("UPDATE tenders SET facts_status = NULL")
        return cur.rowcount
    finally:
        cur.close()
        conn.close()
