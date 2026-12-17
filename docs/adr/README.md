# Architecture Decision Records

Each file records one significant design decision: the situation, what was chosen, the options that were rejected, and the consequences. They follow Michael Nygard's format. A decision is never edited after it is accepted; a later decision supersedes it instead.

| No. | Decision | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-split-into-package.md) | Split the single script into the `tender_scraper` package | Accepted | 2026-12-13 |
| [0002](0002-fastapi-react-instead-of-streamlit.md) | Replace Streamlit with a FastAPI backend and React frontend | Accepted | 2026-12-14 |
| [0003](0003-postgres-arrays-for-embeddings.md) | Store embeddings as `REAL[]` and rank in Python, not pgvector | Accepted | 2026-12-14 |
| [0004](0004-multiple-ai-providers.md) | Support several AI providers behind one adapter, with local fallbacks | Accepted | 2026-12-14 |
| [0005](0005-fixed-length-captcha-decoding.md) | Decode the CAPTCHA to exactly 6 characters ourselves | Accepted | 2026-12-15 |

To add one, copy the newest file, give it the next number, and open a pull request.
