"""Meaning-based search over tender titles.

Each tender gets an embedding (a list of numbers that captures what the title
means) from a small model that runs on this computer, so it is free and works
offline after the first download. A search query gets embedded the same way
and tenders are ranked by how close their meaning is, plus a boost for exact
keyword or ID matches so typing a tender ID still finds it first.
"""

import os
import threading

import numpy as np

# bge-small is ~130 MB, fast on a laptop CPU and strong on short English text.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
# bge models expect this prefix on search queries (not on the documents).
QUERY_PREFIX = os.getenv(
    "EMBEDDING_QUERY_PREFIX", "Represent this sentence for searching relevant passages: "
)

_model = None
_model_lock = threading.Lock()


def embeddings_available():
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        return False
    return True


def _get_model():
    global _model
    with _model_lock:
        if _model is None:
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(EMBEDDING_MODEL)
        return _model


def tender_text(row):
    """The text that represents a tender for search."""
    parts = [str(row.get("title") or "").strip()]
    org = str(row.get("organisation_chain") or "").strip()
    if org:
        parts.append(org)
    return ". ".join(p for p in parts if p)


def embed_texts(texts, is_query=False):
    """Return an (n, d) float32 array of L2-normalized embeddings."""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    model = _get_model()
    inputs = [QUERY_PREFIX + t for t in texts] if is_query else list(texts)
    vectors = model.encode(inputs, batch_size=64, normalize_embeddings=True,
                           show_progress_bar=False)
    return np.asarray(vectors, dtype=np.float32)


def embedding_matrix(values):
    """Stack stored embeddings (lists or None) into a matrix.

    Returns (matrix, mask) where mask marks the rows that had an embedding.
    """
    values = list(values)
    mask = np.array([v is not None and len(v) > 0 for v in values], dtype=bool)
    if not mask.any():
        return np.zeros((0, 0), dtype=np.float32), mask
    matrix = np.asarray([v for v, ok in zip(values, mask) if ok], dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms, mask


def rank_tenders(df, query, query_embedding=None, min_similarity=0.55, keyword_boost=2.0):
    """Score tenders in ``df`` against ``query``.

    Returns a copy of the matching rows with a ``match_score`` column, best
    first. A row matches if its meaning is close enough to the query or the
    query text appears in its title, ID, reference number, organisation or
    document facts. Exact text
    matches always rank above meaning-only matches (similarity is at most 1, the boost is 2).
    """
    query = (query or "").strip()
    if df.empty or not query:
        return df.assign(match_score=np.nan)

    keyword_hit = np.zeros(len(df), dtype=bool)
    for column in ("title", "tender_id", "reference_number", "organisation_chain", "facts_summary"):
        if column in df.columns:
            keyword_hit |= df[column].astype(str).str.contains(query, case=False, regex=False).to_numpy()

    similarity = np.zeros(len(df), dtype=np.float32)
    if query_embedding is not None and "embedding" in df.columns:
        matrix, mask = embedding_matrix(df["embedding"])
        if mask.any():
            similarity[mask] = matrix @ np.asarray(query_embedding, dtype=np.float32)

    score = similarity + keyword_boost * keyword_hit
    keep = keyword_hit | (similarity >= min_similarity)
    result = df.loc[keep].copy()
    result["match_score"] = score[keep]
    return result.sort_values("match_score", ascending=False, kind="stable")
