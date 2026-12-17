# 0001. Split the single script into the `tender_scraper` package

- Status: Accepted
- Date: 2026-12-13
- Pull request: #1

## Context

The whole application lived in one 2,565-line file, `str.py`: Streamlit pages, SQL schema, the Playwright scraper, CAPTCHA OCR, download checks and file deletion. Any change risked breaking something unrelated, nothing could be unit-tested without starting Streamlit, and two people could not work on it at once without conflicts.

## Decision

Move the code into a package, `tender_scraper/`, with one module per responsibility (`config`, `db`, `scraper`, `captcha`, `downloads`, `controller`, `file_server`, `maintenance`, `expiry`, `duplicates`), and keep a thin entry point (`app.py`). The split was a pure refactoring: behaviour had to stay identical, which was checked by running the old and new versions side by side.

## Options considered

1. Keep one file and add comments. Rejected: does not solve testability or merge conflicts.
2. Split by technical layer only (ui, logic, data). Rejected: the logic layer would still be one large file.
3. Split by responsibility (chosen).

## Consequences

- Modules can be imported and tested on their own; this made the later test suite possible.
- Later features (AI search, facts, alerts, new UI) were added as new modules instead of growing one file.
- The entry file was renamed `str.py` to `app.py`, so the run command changed.
