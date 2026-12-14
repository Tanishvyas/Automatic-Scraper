"""Search box and filters for the tender table (no Streamlit here, so it is testable)."""

import pandas as pd

from . import semantic

EMD_BANDS = {
    "Any": (None, None),
    "No EMD": (0, 0),
    "Up to ₹1 lakh": (0.01, 100_000),
    "₹1 to 5 lakh": (100_000, 500_000),
    "₹5 to 25 lakh": (500_000, 2_500_000),
    "Above ₹25 lakh": (2_500_000, None),
}
CLOSING_WINDOWS = {"Any time": None, "Next 3 days": 3, "Next 7 days": 7, "Next 14 days": 14, "Next 30 days": 30}


def filter_tenders(df, query="", smart=True, org="All", sector_choice=None,
                   portal_category="All", closing="Any time", emd_band="Any",
                   strictness=0.55, query_embedding=None, now=None,
                   my_turnover=None, max_months=None):
    """Apply the dashboard's search box and filters to the tender table.

    ``my_turnover`` (rupees) keeps tenders whose required turnover is at most
    that, and ``max_months`` those that must be finished within that many
    months. Tenders whose documents don't state the figure are kept.
    """
    out = df.copy()
    if my_turnover and "min_turnover" in out.columns:
        need = pd.to_numeric(out["min_turnover"], errors="coerce")
        out = out[need.isna() | (need <= float(my_turnover))]
    if max_months and "completion_months" in out.columns:
        months = pd.to_numeric(out["completion_months"], errors="coerce")
        out = out[months.isna() | (months <= float(max_months))]
    if org != "All":
        out = out[out["organisation_chain"] == org]
    if sector_choice:
        out = out[out["sector"].isin(sector_choice)]
    if portal_category != "All" and "tender_category" in out.columns:
        out = out[out["tender_category"] == portal_category]
    days = CLOSING_WINDOWS.get(closing)
    if days and "closes_at" in out.columns:
        now = now or pd.Timestamp.now()
        closes = pd.to_datetime(out["closes_at"], errors="coerce")
        out = out[(closes >= now) & (closes <= now + pd.Timedelta(days=days))]
    low, high = EMD_BANDS.get(emd_band, (None, None))
    if (low is not None or high is not None) and "emd_value" in out.columns:
        emd = pd.to_numeric(out["emd_value"], errors="coerce")
        keep = emd.notna()
        if low is not None:
            keep &= emd >= low
        if high is not None:
            keep &= emd <= high
        out = out[keep]
    query = (query or "").strip()
    if query:
        if smart and query_embedding is not None:
            out = semantic.rank_tenders(out, query, query_embedding, min_similarity=strictness)
        else:
            out = semantic.rank_tenders(out, query, None)
    return out
