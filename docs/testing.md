# Testing and Evaluation

How T-ATS is verified: automated tests, continuous integration, and the accuracy measurements for its two "fuzzy" parts (CAPTCHA reading and search ranking).

## 1. Strategy

| Level | What it covers | Tools | Runs |
| --- | --- | --- | --- |
| Unit | Pure logic: CAPTCHA decoding, EMD and date parsing, sector rules, ranking, filters, accuracy measures, provider choice | pytest | Every push (CI) and locally |
| Integration | Real PostgreSQL (schema, enrichment, facts, saved searches), real archive tools (bsdtar, unar, 7z), the AI SDKs against a local HTTP stub | pytest with `TEST_DB_NAME`, fixtures | CI (Postgres service) and locally |
| System (mock portal) | The whole scan loop in a real headless Chromium against `tests/fixtures/mock_portal.html`, which copies the Dec 2026 portal layout: search form, CAPTCHA, results paging, details, document links | pytest + Playwright | CI and locally |
| Build | The frontend type-checks and builds; the Docker image builds | `npm run build`, `docker build` | CI |
| Acceptance | Scans against the live portals, the dashboard used by the owner | Manual, see section 5 | Before merging a scraper change |
| Evaluation | CAPTCHA accuracy on real samples, search ranking quality on judged queries | `scripts/evaluate_*.py` | After changes to `captcha.py`, `search.py`, `semantic.py` |

Principles:

- Tests never touch the real portals or paid APIs. The portal is a local HTML fixture; AI providers are a local HTTP stub or a monkeypatched function.
- Database tests only run when `TEST_DB_NAME` names a throwaway database, because they wipe it.
- A test that needs a missing tool (for example `unar`) skips with a reason instead of failing, so the suite runs anywhere. CI installs every tool and a database, so only the RAR-through-7z case skips there (Ubuntu's 7z has no RAR codec).

## 2. Test inventory

| File | Tests | Covers (requirements) |
| --- | --- | --- |
| `test_captcha.py` | 10 | Fixed-length decoding of merged, faint and extra characters; never typing a short guess; saving samples (FR-4) |
| `test_portal_mock.py` | 2 | Search, paging and details on the mock portal; full `run_scraper` end to end with downloads and a scan run record (FR-5 to FR-8, NFR-1) |
| `test_archives.py` | 10 | `.rar` (RAR5 and solid RAR4), `.7z`, nested zips, tool fallback, broken archives, path traversal, archive folder pages (FR-11, FR-13, NFR-4) |
| `test_search.py` | 9 | EMD and date parsing, keyword sector rules, similar-sector voting, smart ranking by meaning, combined filters (FR-14 to FR-17) |
| `test_enrich_db.py` | 2 | Enrichment pipeline on a real database, AI labels reused by similar tenders (FR-17, NFR-2) |
| `test_facts_alerts.py` | 6 | PDF text order, facts storage, turnover and duration filters, saved searches flag only new matches and send email (FR-18, FR-21, FR-22) |
| `test_llm.py` | 5 | Provider order and fallback, strict JSON schema, exact Gemini and Groq request formats (FR-17, FR-18) |
| `test_evaluation.py` | 4 | Accuracy measures and the CAPTCHA evaluation script |
| `test_api.py` | 7 | Request validation, OpenAPI docs, search and detail endpoints, delete only inside the download folder, saved-search lifecycle, scan run list (FR-8, FR-14, FR-16, FR-21, FR-23, NFR-4) |
| `test_housekeeping.py` | 11 | Duplicate candidates by ID and metadata, portal date formats, expiry deletes rows and folders, scan settings persist (FR-1, FR-20, FR-23) |
| **Total** | **68** | 60 test functions, some run with several inputs |

Measured on 17 Dec 2026 inside the Docker image with a PostgreSQL 16 database: **67 passed, 1 skipped** (Ubuntu's 7z cannot read RAR; `bsdtar` and `unar` cover that case), **68% line coverage** of `tender_scraper/`. The lowest-covered modules are `controller.py` (25%, threads and scheduling) and `api.py` (58%, scan control and file endpoints); raising those is tracked as an issue.

Requirements with no automated test yet (automatic scan scheduling, statistics and the React screens) are listed in [requirements.md section 6](requirements.md#6-traceability) and tracked as GitHub issues.

## 3. Running the tests

```bash
pip install -r requirements-dev.txt
playwright install chromium
pytest                                    # unit tests; DB tests skip

createdb tenders_test                     # a throwaway database, it gets wiped
TEST_DB_NAME=tenders_test pytest -rs      # everything, with skip reasons

pytest --cov=tender_scraper --cov-report=term-missing   # coverage
```

On macOS, `brew install tesseract unar p7zip` installs the external tools the archive and CAPTCHA tests use.

## 4. Continuous integration

`.github/workflows/ci.yml` runs on every push to `main` and every pull request:

1. **tests**: Ubuntu, Python 3.12, a PostgreSQL 16 service, Tesseract and archive tools, Chromium. Runs the whole suite with `TEST_DB_NAME` set and uploads JUnit results and a coverage report.
2. **frontend**: `npm ci` and `npm run build` (TypeScript type check plus Vite build).
3. **docker**: builds the production image.

A pull request should only be merged when all three are green. Results are on the repository's Actions tab.

## 5. Manual acceptance checklist

Run before merging any change to `scraper.py`, `portal.py` or `captcha.py`, because the live portal cannot be tested automatically:

- [ ] A scan on etenders.gov.in with Open Tender, Works finds tenders and the CAPTCHA is solved without help.
- [ ] New tenders appear on the Tenders page with title, organisation, EMD and closing date.
- [ ] Their documents open from the tender drawer, including an unpacked `.rar` folder.
- [ ] Stopping a scan mid-way records the run as stopped, and the next scan does not download finished tenders again.
- [ ] Smart search for a phrase finds tenders with different wording.
- [ ] A saved search shows new matches after the next scan.

## 6. Evaluation

### 6.1 CAPTCHA solver

Measured on real portal CAPTCHAs, not synthetic ones:

1. Set `SCRAPER_SAVE_CAPTCHAS=true` in `.env` and run a few scans. Each answered CAPTCHA is saved in `captcha_dataset/` with the guess and whether the portal accepted it.
2. Label the rejected ones: `python scripts/label_captchas.py`.
3. Measure: `python scripts/evaluate_captcha.py --json captcha_results.json`.

It reports the **live acceptance rate** (share of answers the portal accepted, the number that matters in use) and **offline accuracy** of the current solver on all labelled images: exact match, match ignoring case, and per-character accuracy. Hand-labelled images are also reported separately, because accepted images are labelled with the solver's own earlier answer and so favour it. Rerun after any change to `captcha.py` to compare.

### 6.2 Search ranking

1. Pick 15 to 30 realistic queries. For each, list candidates with `python scripts/evaluate_search.py --show "query"` and note which tender IDs are truly relevant.
2. Save them as `docs/evaluation/search_queries.json` (format in `search_queries.example.json`).
3. Score: `python scripts/evaluate_search.py docs/evaluation/search_queries.json`.

It compares keyword search with smart search using precision@10, recall@10, mean reciprocal rank (MRR) and nDCG@10. Rerun after changing the embedding model, `strictness` or ranking code.

### 6.3 Results log

Record each measurement here so progress is visible.

| Date | What changed | CAPTCHA live acceptance | CAPTCHA offline exact (n) | Search P@10 keyword / smart | Search MRR keyword / smart |
| --- | --- | --- | --- | --- | --- |
| | Baseline after PR 7 | to measure | to measure | to measure | to measure |
