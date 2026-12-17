"""Accuracy measures used by scripts/evaluate_captcha.py and evaluate_search.py."""
import json
import math
import os
import sys

import pytest

from tender_scraper import evaluation as ev

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_captcha_scores():
    pairs = [("Ab3dE9", "Ab3dE9"), ("Ab3dE9", "ab3de9"), ("XYZ123", "XYZ12Q"), ("QWERTY", None)]
    s = ev.captcha_scores(pairs)
    assert s["count"] == 4
    assert s["exact"] == 0.25
    assert s["ignoring_case"] == 0.5
    # 6 + 4 + 5 + 0 characters right out of 24
    assert s["per_character"] == pytest.approx(15 / 24)
    assert ev.captcha_scores([]) == {"count": 0}


def test_ranking_measures():
    ranked = ["a", "x", "b", "y", "c"]
    relevant = {"a", "b", "z"}
    assert ev.precision_at_k(ranked, relevant, 2) == 0.5
    assert ev.recall_at_k(ranked, relevant, 5) == pytest.approx(2 / 3)
    assert ev.reciprocal_rank(["x", "b"], relevant) == 0.5
    assert ev.reciprocal_rank(["x"], relevant) == 0.0
    ideal = 1 + 1 / math.log2(3) + 1 / math.log2(4)
    assert ev.ndcg_at_k(ranked, relevant, 3) == pytest.approx((1 + 1 / math.log2(4)) / ideal)
    assert ev.ndcg_at_k(["a", "b", "z"], relevant, 3) == pytest.approx(1.0)


def test_search_scores_average():
    runs = [(["a", "b"], {"a"}), (["x", "y"], {"y"})]
    s = ev.search_scores(runs, k=2)
    assert s["queries"] == 2
    assert s["precision@2"] == 0.5
    assert s["recall@2"] == 1.0
    assert s["mrr"] == 0.75


def test_captcha_script_reads_saved_dataset(tmp_path, monkeypatch):
    """scripts/evaluate_captcha.py on a folder like the scraper writes."""
    for name, guess, correct, label in (("a", "Ab3dE9", True, "Ab3dE9"),
                                        ("b", "XYZ12Q", False, "XYZ123"),
                                        ("c", "QQQQQQ", False, None)):
        (tmp_path / f"{name}.png").write_bytes(b"png")
        (tmp_path / f"{name}.json").write_text(json.dumps(
            {"filename": f"{name}.png", "guess": guess, "correct": correct, "label": label}))
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import evaluate_captcha
    finally:
        sys.path.pop(0)
    from tender_scraper import captcha
    readings = {"Ab3dE9": "Ab3dE9", "XYZ123": "XYZ123"}
    order = iter(["Ab3dE9", "XYZ123"])
    monkeypatch.setattr(captcha, "_read_captcha", lambda png, length: readings[next(order)])
    result = evaluate_captcha.evaluate(str(tmp_path))
    assert result["samples"] == 3 and result["unlabelled"] == 1
    assert result["live_acceptance_rate"] == pytest.approx(1 / 3)
    assert result["offline_all_labelled"]["exact"] == 1.0
    assert result["offline_hand_labelled"]["count"] == 1
