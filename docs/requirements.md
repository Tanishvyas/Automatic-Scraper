# Software Requirements Specification

Tender Automated Tracking System (T-ATS), repository `automatic-scraper`.

| | |
| --- | --- |
| Version | 1.0 (matches `main` after PR 8) |
| Status | Baseline. Change it through a pull request, like code. |
| Related | [Architecture](architecture.md), [Testing and evaluation](testing.md), [Decisions](adr/) |

## 1. Introduction

### 1.1 Problem

Indian central government bodies and public sector companies publish their tenders on the NIC eProcurement portals (etenders.gov.in and eprocure.gov.in). Finding relevant tenders there is slow manual work:

- Each search needs a CAPTCHA, and the portal limits how fast pages can be opened.
- Tender pages have no stable links, so a tender cannot simply be bookmarked.
- Documents come as zip bundles that often hold further `.rar` or `.7z` archives.
- Titles are short and inconsistent, so keyword search misses tenders with different wording.
- The eligibility rules that decide whether a firm can bid (turnover, experience, completion time) are only inside the PDFs.

### 1.2 Purpose and scope

T-ATS collects tenders from those portals automatically, keeps their details and documents in one place, makes them searchable by meaning, and reads the key bidding facts out of the documents. It is a single-user desktop tool that runs on the user's own machine or in Docker.

Out of scope: submitting bids, logging in to the portals with a bidder's digital signature certificate, portals other than the two NIC ones, and use by several people at once.

### 1.3 Users

| User | Needs |
| --- | --- |
| Bid manager at a contracting firm (primary) | Sees every new tender in their sectors without visiting the portals, filters out tenders they cannot qualify for, gets told about new matches. |
| Administrator (often the same person) | Installs and configures the tool, chooses what to scan, keeps the database and download folder healthy. |

### 1.4 Definitions

| Term | Meaning |
| --- | --- |
| Tender | One procurement notice on the portal, identified by its Tender ID. |
| EMD | Earnest Money Deposit, the security a bidder pays with the bid. |
| Scan | One run of the scraper over the chosen portals and search options. |
| Enrichment | The steps after a scan that add typed fields, embeddings, sectors and document facts. |
| Sector | One of the app's own categories (for example Civil Works & Construction), separate from the portal's category. |
| Document facts | Structured eligibility and contract terms read from a tender's PDFs by an AI model. |
| Saved search | A stored query and filter set that is re-checked after every scan. |

## 2. Overall description

### 2.1 Product context

T-ATS sits between the user and the portals. It drives a headless Chromium browser like a person would, stores everything in PostgreSQL and a local folder, and serves a web dashboard on `localhost`. Optional cloud AI services (Gemini, Groq, Claude) are used only for sector labels and document facts; everything else works offline.

### 2.2 Constraints

- C1. The portals offer no API. Data can only be read through the web pages, so a portal redesign can break scraping. All layout-specific code must stay in one module (`portal.py`).
- C2. Every search needs a 6-character, case-sensitive CAPTCHA.
- C3. The portal shows a "Maximum limit reached" CAPTCHA when pages are opened too fast.
- C4. Free AI tiers limit requests and tokens per minute.
- C5. Python 3.12+, PostgreSQL 14+, a Chromium build that matches the Playwright version.
- C6. Secrets (database password, API keys, SMTP password) must never be stored in the repository.

### 2.3 Assumptions

- A1. The user's machine is on whenever automatic scans should run.
- A2. The portals' public pages stay readable without login.
- A3. Most tender PDFs have a text layer; scanned PDFs are skipped for facts.

## 3. Functional requirements

Priorities: **M** must, **S** should, **C** could.

### Scanning

| ID | Requirement | Pri |
| --- | --- | --- |
| FR-1 | The user can choose portals, tender types, tender categories and product categories to scan, and the choice persists across restarts. | M |
| FR-2 | The user can start and stop a scan from the dashboard and watch its log live. | M |
| FR-3 | The system can scan automatically at a chosen interval while it is running. | S |
| FR-4 | The system solves the portal CAPTCHA without help, always entering exactly 6 characters, and asks for a new image rather than submitting a guess of the wrong length. | M |
| FR-5 | The system pauses between tenders and recovers from the portal's rate-limit dialog. | M |
| FR-6 | For each tender found, the system saves its details (ID, reference, organisation, type, category, EMD, dates, title, value, location, work description) before downloading anything. | M |
| FR-7 | A tender that is already stored and fully downloaded is skipped on later scans. | M |
| FR-8 | Every scan is recorded with its trigger, start and end time, status, number of new tenders and any error. | S |

### Documents

| ID | Requirement | Pri |
| --- | --- | --- |
| FR-9 | The system downloads each tender's document bundle into `tender_downloads/<organisation>/<tender>/`. | M |
| FR-10 | Downloads are verified (non-empty, valid PDF or zip) and retried up to 3 times; failures stay visible and are retried on the next scan. | M |
| FR-11 | Archives inside the bundle (`.zip`, `.rar` including solid RAR 4, `.7z`) are unpacked next to themselves, and an archive entry cannot write outside its folder. | M |
| FR-12 | The SHA-256 and size of each stored bundle are recorded, and identical files across tenders are reported. | S |
| FR-13 | The user can open any stored document or unpacked folder from the dashboard. | M |

### Search and insight

| ID | Requirement | Pri |
| --- | --- | --- |
| FR-14 | The user can search tenders by words in the title, organisation, ID or document facts. | M |
| FR-15 | Smart search ranks tenders by meaning using local embeddings, while exact words and tender IDs still rank first. | S |
| FR-16 | The user can filter by organisation, sector, portal category, closing window, EMD band, own annual turnover and maximum completion time. | M |
| FR-17 | Every tender gets a sector: from an AI model when a key is set, otherwise from the most similar AI-labelled tenders, otherwise from keyword rules. | S |
| FR-18 | When an AI key is set, the system reads up to N tenders' documents per scan and stores a summary, turnover, experience, completion period, eligibility, required documents and notable conditions. | S |
| FR-19 | The dashboard shows statistics: totals, new tenders in the last 24 hours, tenders by sector and how each sector was assigned, downloads waiting for a retry, and recent scans. | C |
| FR-20 | Possible duplicate tenders (same normalised ID or similar metadata) are listed for review and never merged automatically. | S |

### Saved searches and housekeeping

| ID | Requirement | Pri |
| --- | --- | --- |
| FR-21 | The user can save a search with its filters; after each scan, tenders that newly match are flagged. | S |
| FR-22 | If SMTP settings and an address are given, new matches are emailed. | C |
| FR-23 | The user can delete tenders together with their files, and remove tenders whose bid window has closed. | M |
| FR-24 | The dashboard has a light and a dark theme, and remembers the choice. | C |

## 4. Non-functional requirements

| ID | Category | Requirement | How it is checked |
| --- | --- | --- | --- |
| NFR-1 | Reliability | An interrupted scan loses no stored tender; the next scan resumes and re-verifies files. | `test_run_scraper_end_to_end`, `reconcile_existing_downloads` |
| NFR-2 | Reliability | A failure in one enrichment step (embeddings, sectors, facts, alerts) does not stop the others or the scan. | `run_enrichment` design, `test_enrichment_fills_fields_and_falls_back_locally` |
| NFR-3 | Data integrity | One document record per tender, enforced by a unique index and a cascading foreign key; tender IDs are compared after normalising case and spaces. | Schema in `db.py`, `test_enrich_db.py` |
| NFR-4 | Security | Secrets come only from environment variables or `.env`, which git ignores. The file server and API refuse paths outside the download folder. Archive extraction rejects path traversal. | `.gitignore`, `test_nested_zip_cannot_escape_its_folder`, `test_delete_removes_rows_and_only_files_inside_the_download_folder` |
| NFR-5 | Security | The dashboard listens on 127.0.0.1 by default and is not exposed to the network unless configured. | `app.py` defaults |
| NFR-6 | Performance | Search and filtering over 10,000 tenders answers in under 1 second on a laptop (embeddings are pre-computed; queries are cached). | Manual check, see [testing](testing.md) |
| NFR-7 | Portal etiquette | At least `SCRAPER_TENDER_DELAY` seconds (default 4) between tender pages. | `config.py`, `scraper.py` |
| NFR-8 | Cost | Works with no paid service. AI calls are optional, each tender is sent to the AI at most once per task, and facts are capped per scan. | `llm.py`, `TENDER_FACTS_PER_RUN` |
| NFR-9 | Maintainability | Portal layout code is isolated in `portal.py`; business logic modules have no web framework imports and are unit-testable. | Module structure, [architecture](architecture.md) |
| NFR-10 | Portability | Runs on macOS, Linux and Windows with Python, and anywhere with Docker via `docker compose up`. | Dockerfile, CI `docker` job |
| NFR-11 | Reproducibility | Python dependencies are pinned to exact versions and tested together in CI. | `requirements.txt`, CI |
| NFR-12 | Usability | Every action in the dashboard gives visible feedback (live log, toasts, status badges). | Manual check |

## 5. Use cases

### UC-1 Run a scan

- **Actor:** bid manager. **Precondition:** database reachable.
- **Main flow:** 1) The user opens the Scanner page and picks portals and categories (FR-1). 2) The user presses Start (FR-2). 3) The system opens Advanced Search, solves the CAPTCHA (FR-4) and reads the result pages. 4) For each new tender it saves the details (FR-6), downloads and verifies the bundle (FR-9, FR-10) and unpacks archives (FR-11). 5) After the last page it runs enrichment (FR-15 to FR-18) and checks saved searches (FR-21). 6) The scan is recorded (FR-8).
- **Alternative flows:** 3a) CAPTCHA rejected: load a new image and try again, up to 10 times. 4a) Download fails: record the error and move on; it is retried next scan. 2a) The user presses Stop: the scraper stops at the next safe point and the run is recorded as stopped.

### UC-2 Find tenders I can bid for

- **Actor:** bid manager.
- **Main flow:** 1) The user types a query on the Tenders page, with Smart search on (FR-14, FR-15). 2) The user sets sector, closing window, EMD band and own turnover (FR-16). 3) The system shows ranked results with key facts. 4) The user opens a tender to see details, facts and documents (FR-13, FR-18).

### UC-3 Get told about new matches

- **Main flow:** 1) From UC-2, the user saves the search, optionally with an email address (FR-21). 2) After each later scan, the system flags new matches on the Saved page and emails them (FR-22). 3) The user marks them as seen.

### UC-4 Keep the data clean

- **Main flow:** The user reviews duplicate candidates (FR-20), deletes unwanted tenders with their files, and removes expired ones (FR-23).

## 6. Traceability

| Requirement | Module | Tests |
| --- | --- | --- |
| FR-1 | `controller.py` | `test_housekeeping.py` |
| FR-2, FR-3 | `controller.py`, `api.py` | (manual) |
| FR-4 | `captcha.py` | `test_captcha.py`, `scripts/evaluate_captcha.py` |
| FR-5, FR-6, FR-7 | `scraper.py`, `portal.py`, `db.py` | `test_portal_mock.py` |
| FR-8 | `db.py` | `test_portal_mock.py::test_run_scraper_end_to_end`, `test_api.py` |
| FR-9 to FR-13 | `scraper.py`, `downloads.py`, `file_server.py` | `test_archives.py` |
| FR-14, FR-15, FR-16 | `search.py`, `semantic.py`, `api.py` | `test_search.py`, `test_api.py`, `scripts/evaluate_search.py` |
| FR-17 | `sectors.py`, `enrich.py`, `llm.py` | `test_search.py`, `test_enrich_db.py`, `test_llm.py` |
| FR-18 | `facts.py`, `llm.py` | `test_facts_alerts.py`, `test_llm.py` |
| FR-20 | `duplicates.py` | `test_housekeeping.py` |
| FR-21, FR-22 | `alerts.py` | `test_facts_alerts.py`, `test_api.py` |
| FR-23 | `maintenance.py`, `expiry.py` | `test_api.py`, `test_housekeeping.py` |
| FR-19, FR-24 | `frontend/` | (manual) |

Requirements marked "(manual)" have no automated test yet; they are tracked as GitHub issues.
