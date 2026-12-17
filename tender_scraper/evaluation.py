"""Accuracy measures for the CAPTCHA solver and the tender search.

Pure functions with no database or browser, so they are unit-tested in
tests/test_evaluation.py. The command-line tools in scripts/ load real data
and call these.
"""

import math


def captcha_scores(pairs):
    """Accuracy of CAPTCHA readings.

    ``pairs`` is a list of (true label, solver guess); a guess may be None.
    Returns the count, exact-match rate, match rate ignoring letter case,
    and the share of characters read correctly in their position.
    """
    n = len(pairs)
    if not n:
        return {"count": 0}
    exact = sum(1 for label, guess in pairs if guess == label)
    nocase = sum(1 for label, guess in pairs if guess and guess.lower() == label.lower())
    chars = sum(len(label) for label, _ in pairs)
    right = sum(sum(1 for a, b in zip(label, guess or "") if a == b) for label, guess in pairs)
    return {
        "count": n,
        "exact": exact / n,
        "ignoring_case": nocase / n,
        "per_character": right / chars if chars else 0.0,
    }


def precision_at_k(ranked, relevant, k):
    """Share of the top ``k`` results that are relevant."""
    top = list(ranked)[:k]
    return sum(1 for r in top if r in relevant) / k if k else 0.0


def recall_at_k(ranked, relevant, k):
    """Share of the relevant tenders that appear in the top ``k``."""
    if not relevant:
        return 0.0
    return sum(1 for r in list(ranked)[:k] if r in relevant) / len(relevant)


def reciprocal_rank(ranked, relevant):
    """1 / position of the first relevant result (0 if none is found)."""
    for i, r in enumerate(ranked, 1):
        if r in relevant:
            return 1.0 / i
    return 0.0


def ndcg_at_k(ranked, relevant, k):
    """Normalised discounted cumulative gain with binary relevance."""
    dcg = sum(1.0 / math.log2(i + 1) for i, r in enumerate(list(ranked)[:k], 1) if r in relevant)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


def search_scores(runs, k=10):
    """Average ranking quality over several judged queries.

    ``runs`` is a list of (ranked tender ids, set of relevant tender ids).
    """
    if not runs:
        return {"queries": 0}
    n = len(runs)
    return {
        "queries": n,
        f"precision@{k}": sum(precision_at_k(r, rel, k) for r, rel in runs) / n,
        f"recall@{k}": sum(recall_at_k(r, rel, k) for r, rel in runs) / n,
        "mrr": sum(reciprocal_rank(r, rel) for r, rel in runs) / n,
        f"ndcg@{k}": sum(ndcg_at_k(r, rel, k) for r, rel in runs) / n,
    }
