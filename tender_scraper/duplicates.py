"""Finding possible duplicate tenders for review."""

import re
import collections

import pandas as pd

from .db import normalize_tender_id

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
