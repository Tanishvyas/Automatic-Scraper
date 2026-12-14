"""Sector taxonomy and the three ways a tender gets its sector.

1. ``llm_sectors``: Claude reads a batch of titles and picks one sector each.
   Used when an Anthropic credential is configured.
2. ``similar_sector``: free and local. Copies the sector that Claude gave the
   most similar already-labelled tenders (by title embedding).
3. ``rule_sector``: free and local keyword rules, the last fallback.

The sector list is the single place to change the categories.
"""

import os
import re
from typing import List, Literal

import numpy as np

OTHER = "Other"

# Sector name -> keywords (lowercase, matched on word boundaries).
SECTOR_KEYWORDS = {
    "Civil Works & Construction": [
        "construction", "constructing", "civil", "road", "roads", "building", "bridge",
        "culvert", "repair", "repairs", "renovation", "flooring", "plaster", "painting",
        "boundary wall", "cc road", "bituminous", "pavement", "retaining wall",
        "earthwork", "masonry", "quarters", "toilet block", "shed",
    ],
    "Water & Sanitation": [
        "water supply", "pipeline", "pipe line", "sewer", "sewerage", "sewage", "drain",
        "drainage", "borewell", "bore well", "tube well", "overhead tank", "stp",
        "sanitation", "desilting", "canal", "irrigation", "ro plant",
    ],
    "Electrical & Power": [
        "electrical", "electric", "electrification", "transformer", "substation",
        "sub station", "cable", "cabling", "lighting", "street light", "led", "solar",
        "power", "ht", "lt", "switchgear", "panel", "earthing", "wiring", "dg set",
        "generator", "ups", "battery", "batteries",
    ],
    "IT, Software & Telecom": [
        "software", "computer", "computers", "server", "servers", "laptop", "laptops",
        "desktop", "printer", "printers", "network", "networking", "website", "portal",
        "erp", "it", "data centre", "data center", "telecom", "optical fibre",
        "optical fiber", "ofc", "wifi", "wi-fi", "cctv", "biometric", "digitization",
        "digitisation", "license", "licence", "firewall",
    ],
    "Medical & Healthcare": [
        "medicine", "medicines", "drug", "drugs", "medical", "surgical", "hospital",
        "diagnostic", "pharma", "pharmaceutical", "x-ray", "ventilator", "reagent",
        "reagents", "lab", "laboratory", "dental", "ayush", "vaccine",
    ],
    "Machinery & Equipment": [
        "pump", "pumps", "machine", "machinery", "spares", "spare parts", "crane",
        "mechanical", "compressor", "valve", "valves", "bearing", "bearings",
        "equipment", "tools", "fabrication", "lift", "elevator", "hvac",
        "air conditioner", "air conditioning",
    ],
    "Vehicles & Transport": [
        "vehicle", "vehicles", "bus", "buses", "truck", "trucks", "car", "cars",
        "taxi", "transport", "transportation", "jeep", "ambulance", "tyre", "tyres",
        "logistics", "freight",
    ],
    "Railways": [
        "railway", "railways", "rail", "track", "coach", "coaches", "wagon", "wagons",
        "locomotive", "signalling", "signaling", "railway station",
    ],
    "Consultancy & Professional Services": [
        "consultancy", "consultant", "consultants", "survey", "dpr",
        "detailed project report", "audit", "feasibility", "study", "design",
        "advisory", "training", "third party inspection", "project management",
    ],
    "Facility & Manpower Services": [
        "housekeeping", "security services", "security guard", "security guards",
        "manpower", "outsourcing", "cleaning", "catering", "canteen", "mess",
        "operation and maintenance", "o&m", "amc", "annual maintenance",
        "pest control", "gardening", "horticulture maintenance",
    ],
    "Furniture & Office Supplies": [
        "furniture", "stationery", "office", "printing", "chairs", "tables",
        "almirah", "cupboard", "uniform", "uniforms", "paper",
    ],
    "Agriculture, Forest & Environment": [
        "seed", "seeds", "fertilizer", "fertiliser", "plantation", "afforestation",
        "forest", "nursery", "agriculture", "agricultural", "horticulture",
        "fisheries", "veterinary", "dairy", "pollution", "waste management",
        "solid waste",
    ],
}

SECTORS = list(SECTOR_KEYWORDS) + [OTHER]
SectorName = Literal[tuple(SECTORS)]  # type: ignore[valid-type]

_PATTERNS = {
    sector: [re.compile(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])") for word in words]
    for sector, words in SECTOR_KEYWORDS.items()
}


def rule_sector(title):
    """Pick the sector whose keywords appear most often in the title."""
    text = str(title or "").lower()
    best, best_hits = OTHER, 0
    for sector, patterns in _PATTERNS.items():
        hits = sum(1 for pattern in patterns if pattern.search(text))
        if hits > best_hits:
            best, best_hits = sector, hits
    return best


def similar_sector(embedding, labelled_embeddings, labelled_sectors, k=7, min_share=0.5):
    """Vote among the k most similar Claude-labelled tenders.

    Embeddings must be L2-normalized. Returns None when there is no clear
    winner, so the caller can fall back to keyword rules.
    """
    if embedding is None or labelled_embeddings is None or len(labelled_sectors) == 0:
        return None
    sims = labelled_embeddings @ np.asarray(embedding, dtype=np.float32)
    top = np.argsort(-sims)[:k]
    votes = {}
    for idx in top:
        weight = max(float(sims[idx]), 0.0)
        votes[labelled_sectors[idx]] = votes.get(labelled_sectors[idx], 0.0) + weight
    total = sum(votes.values())
    if total <= 0:
        return None
    sector, weight = max(votes.items(), key=lambda item: item[1])
    return sector if weight / total >= min_share else None


# --------------------------------------------------------------------------- #
# Claude labelling
# --------------------------------------------------------------------------- #
def llm_available():
    """True when an Anthropic credential is configured for this process."""
    if os.getenv("TENDER_AI_DISABLE_LLM"):
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
                or os.getenv("ANTHROPIC_PROFILE")
                or os.path.isdir(os.path.expanduser("~/.config/anthropic")))


_SYSTEM_PROMPT = (
    "You sort Indian government procurement tenders (from the CPPP eProcurement "
    "portal) into sectors so suppliers can find work relevant to them. For each "
    "tender you get its id, title, buyer organisation and the portal's own category "
    "(Works, Goods or Services). Choose the one sector that best describes what is "
    "being bought or built. Pick by the main deliverable: 'Supply of LED street "
    "lights' is Electrical & Power, 'Construction of hospital building' is Civil "
    "Works & Construction, 'Hiring of vehicles for hospital' is Vehicles & Transport. "
    "Use Other only when no sector fits. Return one entry per tender id given."
)


def llm_sectors(rows, model=None):
    """Label ``rows`` (dicts with tender_id, title, organisation_chain,
    tender_category) with Claude. Returns {tender_id: sector}.

    Raises on API errors so the caller can fall back to local labelling.
    """
    if not rows:
        return {}
    import anthropic
    from pydantic import BaseModel

    class TenderSector(BaseModel):
        tender_id: str
        sector: SectorName

    class SectorBatch(BaseModel):
        labels: List[TenderSector]

    lines = []
    for row in rows:
        lines.append(
            f"- id: {row['tender_id']} | title: {str(row.get('title') or '')[:400]} | "
            f"organisation: {str(row.get('organisation_chain') or '')[:150]} | "
            f"portal category: {row.get('tender_category') or 'unknown'} | "
            f"portal product category: {row.get('product_category') or 'unknown'}"
        )
    prompt = "Sectors: " + "; ".join(SECTORS) + "\n\nTenders:\n" + "\n".join(lines)

    model = model or os.getenv("TENDER_LLM_MODEL", "claude-opus-5-5")
    extra = {}
    if "haiku" not in model:
        # Retry on another model if this one declines; Haiku has no server-side fallback.
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    client = anthropic.Anthropic()
    response = client.beta.messages.parse(
        model=model,
        max_tokens=16000,
        system=_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
        output_format=SectorBatch,
        **extra,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise RuntimeError(f"Claude did not label this batch (stop reason: {response.stop_reason}).")
    wanted = {str(row["tender_id"]) for row in rows}
    return {
        label.tender_id: label.sector
        for label in response.parsed_output.labels
        if label.tender_id in wanted
    }
