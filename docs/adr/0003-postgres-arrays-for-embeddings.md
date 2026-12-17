# 0003. Store embeddings as `REAL[]` and rank in Python, not pgvector

- Status: Accepted
- Date: 2026-12-14
- Pull request: #2

## Context

Smart search needs a 384-number embedding per tender title (model `BAAI/bge-small-en-v1.5`) and cosine-similarity ranking. The obvious tool is the pgvector extension, but the user's PostgreSQL is a plain Homebrew install, and the expected data size is thousands to tens of thousands of tenders, not millions.

## Decision

Store each embedding in a `REAL[]` column on `tenders`, load them with the tender table, and rank with NumPy in `semantic.rank_tenders()`. Combine similarity with a keyword boost so exact words and tender IDs still come first.

## Options considered

1. pgvector with an HNSW index. Faster at large scale, but needs an extension installed and superuser rights; a hurdle for a desktop tool.
2. A separate vector database (Chroma, FAISS file). Another moving part to back up and keep in sync.
3. `REAL[]` plus NumPy (chosen).

## Consequences

- Works on any PostgreSQL with no setup.
- Ranking 10,000 vectors in NumPy takes milliseconds, well within NFR-6.
- Above roughly 200,000 tenders this should be revisited; switching to pgvector would only change `db.py` and `semantic.py`.
