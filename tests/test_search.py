from decimal import Decimal

import numpy as np
import pandas as pd

from tender_scraper import sectors, semantic
from tender_scraper.enrich import parse_emd
from tender_scraper.expiry import parse_dt
from tender_scraper.search import filter_tenders


def test_parse_emd_handles_portal_formats():
    assert parse_emd("1,00,000") == Decimal("100000")
    assert parse_emd("25000.50") == Decimal("25000.50")
    assert parse_emd("Rs. 5,000/-") == Decimal("5000")
    assert parse_emd("NIL") == Decimal(0)
    assert parse_emd("Exempted") == Decimal(0)
    assert parse_emd("N/A") is None
    assert parse_emd(None) is None
    assert parse_emd("see document") is None


def test_parse_portal_dates():
    assert parse_dt("14-Dec-2026 05:00 PM").hour == 17
    assert parse_dt("N/A") is None


def test_rule_sector_examples():
    cases = {
        "Construction of CC road and drain in ward no 5": "Civil Works & Construction",
        "Supply and installation of LED street lights with solar panel": "Electrical & Power",
        "Procurement of laptops and printers": "IT, Software & Telecom",
        "Supply of surgical consumables and medicines": "Medical & Healthcare",
        "Hiring of vehicles on monthly basis": "Vehicles & Transport",
        "Providing housekeeping and security services": "Facility & Manpower Services",
        "Consultancy services for preparation of DPR": "Consultancy & Professional Services",
        "Laying of water supply pipeline": "Water & Sanitation",
        "Something entirely unclear": sectors.OTHER,
    }
    for title, expected in cases.items():
        assert sectors.rule_sector(title) == expected, title


def test_rule_sector_does_not_match_inside_words():
    # "it" must not match inside "kitchen"; "led" not inside "sealed".
    assert sectors.rule_sector("kitchen sealed") == sectors.OTHER


def _unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_similar_sector_votes_and_abstains():
    labelled = np.stack([_unit([1, 0, 0]), _unit([0.9, 0.1, 0]), _unit([0, 1, 0])])
    names = ["Electrical & Power", "Electrical & Power", "Railways"]
    assert sectors.similar_sector(_unit([1, 0.05, 0]), labelled, names, k=3) == "Electrical & Power"
    tie = np.stack([_unit([1, 0, 0]), _unit([0, 1, 0])])
    assert sectors.similar_sector(_unit([1, 1, 0]), tie, ["A", "B"], k=2, min_share=0.6) is None
    assert sectors.similar_sector(_unit([1, 0, 0]), None, []) is None


def _frame():
    return pd.DataFrame([
        {"tender_id": "2026_PWD_1", "reference_number": "R1", "title": "Solar powered street lighting",
         "organisation_chain": "PWD", "sector": "Electrical & Power", "tender_category": "Works",
         "emd_value": 50000, "closes_at": pd.Timestamp("2026-12-16 17:00"),
         "embedding": list(_unit([1, 0, 0]))},
        {"tender_id": "2026_HSP_2", "reference_number": "R2", "title": "Supply of medicines",
         "organisation_chain": "Health Dept", "sector": "Medical & Healthcare", "tender_category": "Goods",
         "emd_value": 0, "closes_at": pd.Timestamp("2027-01-30 17:00"),
         "embedding": list(_unit([0, 1, 0]))},
        {"tender_id": "2026_PWD_3", "reference_number": "R3", "title": "Construction of road",
         "organisation_chain": "PWD", "sector": "Civil Works & Construction", "tender_category": "Works",
         "emd_value": 900000, "closes_at": pd.Timestamp("2026-12-20 17:00"),
         "embedding": None},
    ])


NOW = pd.Timestamp("2026-12-14 12:00")


def test_smart_search_ranks_by_meaning():
    query_vec = _unit([0.95, 0.1, 0])  # close to the lighting tender only
    out = filter_tenders(_frame(), "LED luminaires", smart=True, query_embedding=query_vec, now=NOW)
    assert list(out["tender_id"]) == ["2026_PWD_1"]


def test_keyword_and_id_still_match_without_embeddings():
    out = filter_tenders(_frame(), "2026_PWD_3", smart=True, query_embedding=_unit([0, 1, 0]), now=NOW)
    assert out.iloc[0]["tender_id"] == "2026_PWD_3"
    out = filter_tenders(_frame(), "medicines", smart=False, now=NOW)
    assert list(out["tender_id"]) == ["2026_HSP_2"]


def test_filters_combine():
    df = _frame()
    assert list(filter_tenders(df, org="PWD", now=NOW)["tender_id"]) == ["2026_PWD_1", "2026_PWD_3"]
    assert list(filter_tenders(df, sector_choice=["Medical & Healthcare"], now=NOW)["tender_id"]) == ["2026_HSP_2"]
    assert list(filter_tenders(df, closing="Next 7 days", now=NOW)["tender_id"]) == ["2026_PWD_1", "2026_PWD_3"]
    assert list(filter_tenders(df, emd_band="No EMD", now=NOW)["tender_id"]) == ["2026_HSP_2"]
    assert list(filter_tenders(df, emd_band="₹5 to 25 lakh", now=NOW)["tender_id"]) == ["2026_PWD_3"]
    assert list(filter_tenders(df, portal_category="Goods", now=NOW)["tender_id"]) == ["2026_HSP_2"]


def test_embedding_matrix_skips_missing():
    matrix, mask = semantic.embedding_matrix([[3, 4], None, []])
    assert mask.tolist() == [True, False, False]
    assert np.allclose(matrix[0], [0.6, 0.8])
