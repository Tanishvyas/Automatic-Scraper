# Architecture and Design

How T-ATS is built and why. Requirements IDs (FR-n, NFR-n) refer to [requirements.md](requirements.md). Design decisions are recorded one per file in [adr/](adr/).

GitHub renders the diagrams below (Mermaid). To edit them, paste the code into https://mermaid.live.

## 1. Context

```mermaid
flowchart LR
    user([Bid manager])
    subgraph tats[T-ATS on the user's machine or in Docker]
        app[Dashboard + API + scraper]
        db[(PostgreSQL)]
        files[/tender_downloads/]
    end
    etenders[etenders.gov.in]
    eprocure[eprocure.gov.in]
    ai[Gemini / Groq / Claude APIs<br/>optional]
    smtp[SMTP server<br/>optional]
    hf[Hugging Face<br/>embedding model, first run]

    user -- browser, localhost:8000 --> app
    app -- headless Chromium --> etenders
    app -- headless Chromium --> eprocure
    app --> db
    app --> files
    app -- sectors and document facts --> ai
    app -- alert emails --> smtp
    app -. download once .-> hf
```

## 2. Layers and modules

The code is a layered system. Each layer only calls the one below it, and the business logic has no web framework imports, so it can be tested without a browser or server (NFR-9).

```mermaid
flowchart TB
    subgraph presentation[Presentation: frontend/, React + TypeScript + Vite]
        pages[Tenders, Scanner, Saved, Insights, Tools pages]
    end
    subgraph api[API: tender_scraper/api.py, FastAPI]
        routes[REST endpoints under /api, serves the built frontend]
    end
    subgraph services[Application services]
        controller[controller.py<br/>scan thread, schedule]
        search[search.py<br/>filters]
        alerts[alerts.py<br/>saved searches]
        maint[maintenance.py, expiry.py, duplicates.py]
        enrich[enrich.py<br/>post-scan pipeline]
    end
    subgraph domain[Domain and integration]
        scraper[scraper.py<br/>scan loop, downloads]
        portal[portal.py<br/>portal page layout]
        captcha[captcha.py<br/>CAPTCHA solver]
        downloads[downloads.py<br/>verify, unpack]
        semantic[semantic.py<br/>embeddings]
        sectors[sectors.py]
        facts[facts.py]
        llm[llm.py<br/>AI provider adapter]
        fileserver[file_server.py]
    end
    subgraph data[Data access]
        dbmod[db.py<br/>schema, queries]
        config[config.py<br/>settings from .env]
    end

    pages -- JSON over HTTP --> routes
    routes --> controller & search & alerts & maint & enrich & fileserver
    controller --> scraper & enrich
    scraper --> portal --> captcha
    scraper --> downloads
    enrich --> semantic & sectors & facts & alerts
    sectors --> llm
    facts --> llm
    search --> semantic
    scraper & enrich & alerts & maint --> dbmod
    dbmod --> config
```

| Module | Responsibility | Key public functions |
| --- | --- | --- |
| `api.py` | HTTP interface for the dashboard; input validation with Pydantic models; serves `tender_scraper/web/` | 27 endpoints, see http://localhost:8000/api/docs |
| `controller.py` | One background scan thread; Start/Stop; automatic scans on an interval; scan settings file | `ScraperController.start()`, `get_controller()` |
| `scraper.py` | The scan loop: search plan, result pages, each tender, downloads with retries | `run_scraper()`, `download_documents()` |
| `portal.py` | Everything tied to the portal's page layout (selectors, dropdowns, paging) | `run_search()`, `result_rows()`, `read_tender_details()`, `next_page()` |
| `captcha.py` | Reads the 6-character CAPTCHA with ddddocr (length-forced decoding, case cues) and Tesseract as fallback; saves samples | `solve_captcha()`, `_read_captcha()` |
| `downloads.py` | Verifying files, reconciling the database with the folder, unpacking zip/rar/7z safely | `verify_download_file()`, `reconcile_existing_downloads()`, `extract_archive()` |
| `db.py` | Schema creation and migration on start; tender and scan-run queries | `init_db()`, `start_scrape_run()`, `finish_scrape_run()` |
| `enrich.py` | Post-scan pipeline: typed fields, embeddings, sectors, facts, alerts; each step isolated (NFR-2) | `run_enrichment()` |
| `semantic.py` | Local sentence embeddings and hybrid ranking | `embed_texts()`, `rank_tenders()` |
| `sectors.py` | Sector taxonomy; AI, nearest-neighbour and keyword labelling | `llm_sectors()`, `similar_sector()`, `rule_sector()` |
| `facts.py` | Extracts text from tender PDFs and asks the AI for structured facts | `refresh_facts()` |
| `llm.py` | One interface to Gemini, Groq and Claude with JSON-schema output and fallback | `structured()`, `providers()` |
| `search.py` | Applies the dashboard filters and query to the tender table | `filter_tenders()` |
| `alerts.py` | Saved searches, new-match tracking, email | `create_saved_search()`, `check_saved_searches()` |
| `duplicates.py`, `maintenance.py`, `expiry.py` | Data hygiene | `find_tender_duplicate_candidates()`, `delete_tender_records()`, `cleanup_expired_tenders()` |
| `file_server.py` | Small HTTP server that makes stored documents clickable, with archive folder pages | `start_file_server()` |
| `evaluation.py` | Accuracy measures for the CAPTCHA solver and search | `captcha_scores()`, `search_scores()` |
| `config.py` | All settings, read from environment variables or `.env` | constants |

### Design patterns used

| Pattern | Where | Why |
| --- | --- | --- |
| Adapter | `llm.py` wraps three AI SDKs behind `structured(system, prompt, schema)` | Swap or add providers without touching `sectors.py` or `facts.py` ([ADR 0004](adr/0004-multiple-ai-providers.md)) |
| Chain of responsibility / fallback | Sector labelling: AI, then similar tenders, then keyword rules; LLM providers in order | Works with no key and survives quota errors (NFR-8) |
| Pipeline | `enrich.run_enrichment()` runs independent steps and records each result | One failing step does not stop the rest (NFR-2) |
| Facade | `portal.py` hides the page layout from `scraper.py` | A portal redesign changes one file (C1) |
| Singleton (run once) | `once.run_once` for `init_db()`, the file server, the controller | Schema migration and servers start exactly once per process |
| Repository-style data module | `db.py` owns SQL for tenders and runs | Keeps SQL out of the UI and services |
| Producer / consumer | Scan thread writes log lines into a bounded deque; the API reads them | Live log without blocking the scan |

## 3. Data model

```mermaid
erDiagram
    tenders ||--o| tender_documents : "has one bundle"
    saved_searches ||--o{ saved_search_hits : "matched"
    tenders ||--o{ saved_search_hits : "is matched by"

    tenders {
        varchar tender_id PK
        varchar reference_number
        varchar organisation_chain
        varchar tender_type
        varchar tender_category
        text title
        varchar emd_amount "portal text"
        numeric emd_value "parsed"
        timestamp published_at
        timestamp closes_at
        text pdf_path
        varchar download_status "pending, downloading, downloaded, failed"
        int download_attempts
        varchar sector
        varchar sector_source "llm, similar, rules"
        real_array embedding
        jsonb facts
        text facts_summary
        numeric min_turnover
        numeric completion_months
        timestamptz first_seen_at
        timestamptz last_seen_at
    }
    tender_documents {
        serial id PK
        varchar tender_id FK "unique"
        varchar filename
        text file_path
        char64 file_sha256
        bigint file_size
        timestamptz created_at
    }
    scraper_runs {
        bigserial id PK
        varchar trigger_source "manual, automatic"
        varchar status "running, completed, stopped, failed, interrupted"
        timestamptz started_at
        timestamptz finished_at
        int new_tender_count
        text error_message
    }
    saved_searches {
        serial id PK
        varchar name
        text query
        jsonb filters
        varchar email
        timestamptz created_at
        timestamptz last_checked_at
    }
    saved_search_hits {
        int search_id PK, FK
        varchar tender_id PK
        timestamptz matched_at
        boolean seen
        boolean emailed
    }
```

Integrity rules (NFR-3):

- `tender_documents.tender_id` references `tenders` with `ON DELETE CASCADE`, and a unique index allows one bundle record per tender.
- A unique index on `LOWER(REGEXP_REPLACE(BTRIM(tender_id), '\s+', ''))` stops the same tender being stored twice with different case or spacing. If an old database already has such pairs, they are kept and shown as duplicate candidates instead of being deleted.
- Portal text fields (for example `emd_amount`) are never overwritten; parsed copies (`emd_value`, `closes_at`) sit beside them.
- Schema changes are additive (`ADD COLUMN IF NOT EXISTS`) and run on start, so an older database upgrades itself without a migration tool ([ADR 0003](adr/0003-postgres-arrays-for-embeddings.md) covers why embeddings are a plain `REAL[]`).

## 4. Key flows

### 4.1 Scan (UC-1)

```mermaid
sequenceDiagram
    actor U as User
    participant UI as React dashboard
    participant API as FastAPI
    participant C as ScraperController
    participant S as scraper.py
    participant P as portal.py
    participant CA as captcha.py
    participant D as downloads.py
    participant DB as PostgreSQL
    participant E as enrich.py

    U->>UI: Start scan
    UI->>API: POST /api/scan/start
    API->>C: start()
    C->>DB: insert scraper_runs (running)
    C-)S: run_scraper() in background thread
    S->>DB: load known tenders
    S->>D: reconcile files with database
    loop each portal x search option
        S->>P: run_search()
        P->>CA: solve_captcha()
        CA-->>P: 6-character answer accepted
        loop each result page, each tender
            S->>P: open_tender(), read_tender_details()
            S->>DB: upsert tender (before download)
            S->>S: download bundle, up to 3 tries
            S->>D: verify, unpack archives, SHA-256
            S->>DB: download_status, tender_documents
        end
    end
    C->>E: run_enrichment()
    E->>DB: typed fields, embeddings, sectors, facts
    E->>DB: saved_search_hits (+ email)
    C->>DB: finish scraper_runs (completed / stopped / failed)
    loop every 1.5 s while running
        UI->>API: GET /api/status
        API-->>UI: state + new log lines
    end
```

### 4.2 Search (UC-2)

```mermaid
sequenceDiagram
    participant UI as React dashboard
    participant API as FastAPI
    participant Cache as Tender cache (4 s)
    participant Sem as semantic.py
    participant Srch as search.py

    UI->>API: POST /api/tenders/query {query, filters, sort, page}
    API->>Cache: get tender table
    alt smart search on and embeddings exist
        API->>Sem: embed query (cached)
    end
    API->>Srch: filter_tenders(df, query, filters)
    Srch->>Sem: rank_tenders (cosine similarity + keyword boost)
    Srch-->>API: filtered, ranked rows
    API-->>UI: page of rows + facets + totals
```

### 4.3 Document facts

```mermaid
sequenceDiagram
    participant E as enrich.py
    participant F as facts.py
    participant L as llm.py
    participant G as Gemini
    participant Q as Groq
    participant DB as PostgreSQL

    E->>F: refresh_facts(limit = TENDER_FACTS_PER_RUN)
    F->>DB: tenders with downloads and no facts yet
    loop each tender
        F->>F: extract text (notice first, then tender document)
        F->>L: structured(system, text, TenderFacts schema, task="facts")
        L->>G: request with JSON schema
        alt Gemini fails (quota, error)
            L->>Q: same request, text trimmed to fit
        end
        L-->>F: validated TenderFacts
        F->>DB: facts JSONB, summary, min_turnover, completion_months
    end
```

## 5. Deployment

```mermaid
flowchart LR
    subgraph host[User's Mac, Linux or Windows machine]
        browser[Web browser]
        subgraph compose[docker compose]
            appc[app container<br/>Python 3.12, Chromium, Tesseract, unar<br/>ports 8000, 8503]
            dbc[(db container<br/>postgres:16)]
        end
        v1[(appdata volume<br/>downloads, settings, CAPTCHAs, model cache)]
        v2[(pgdata volume)]
    end
    browser -- :8000 dashboard --> appc
    browser -- :8503 documents --> appc
    appc -- 5432 --> dbc
    appc --- v1
    dbc --- v2
```

Two ways to run it:

1. **Directly with Python** (`python app.py`): needs Python, PostgreSQL, Chromium via Playwright, and Tesseract on the machine. This also lets you watch the browser (`SCRAPER_HEADLESS=false`) and type a CAPTCHA by hand.
2. **Docker Compose** (`docker compose up --build`): everything included; data stays in two named volumes. The browser runs headless only.

The prebuilt frontend is committed in `tender_scraper/web/`, so neither way needs Node.js ([ADR 0002](adr/0002-fastapi-react-instead-of-streamlit.md)).

## 6. Cross-cutting concerns

- **Configuration:** `config.py` and `llm.py` read environment variables, with `.env` loaded by python-dotenv. `.env.example` documents every setting.
- **Concurrency:** one scan thread at a time, guarded by locks in `ScraperController`. FastAPI serves requests on a thread pool; the tender table is cached for 4 seconds so polling is cheap.
- **Error handling:** portal errors retry with bounded attempts; download failures are stored on the tender row; enrichment steps fail independently; scan runs left `running` for 12 hours are marked `interrupted` on start.
- **Security:** see NFR-4 and NFR-5. Path handling in the file server and API resolves real paths and rejects anything outside the download folder.
- **Logging:** the scan log is kept in memory (last 500 lines) and streamed to the dashboard; scan outcomes are stored in `scraper_runs`.
