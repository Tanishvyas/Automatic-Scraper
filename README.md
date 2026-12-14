# Automatic Scraper: Tender Scraping and Document Management

A Python app that collects tender listings from a procurement portal with Playwright, stores metadata in PostgreSQL, downloads and verifies the tender documents into `tender_downloads/`, and shows everything in a Streamlit dashboard.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
cp .env.example .env             # then put your PostgreSQL settings in .env
streamlit run app.py
```

PostgreSQL must be running and the database named in `.env` must exist. The app creates its tables on start. `pytesseract` also needs the Tesseract program installed on your system.

Tenders often pack their price bid (BOQ) as a `.rar` inside the document bundle. The scraper unpacks every `.rar`, `.7z` and nested `.zip` into a folder of the same name next to it (`PriceBid.rar` becomes `PriceBid/`), and clicking the archive in the document listing opens that folder. On macOS the built-in `bsdtar` handles most RAR files. For the older "solid" RAR 4 kind it cannot read, install unar: `brew install unar`.

## Files

| File | Purpose |
| --- | --- |
| `app.py` | Entry point for `streamlit run app.py` |
| `tender_scraper/config.py` | Settings from `.env` (database, download folder, file server port) |
| `tender_scraper/ui.py` | Streamlit dashboard: sidebar controls, tender table, deletion tools |
| `tender_scraper/controller.py` | Background scraper thread, Start/Stop and automatic checks |
| `tender_scraper/scraper.py` | Playwright scraping of the portal and document downloads |
| `tender_scraper/captcha.py` | CAPTCHA solving with ddddocr and Tesseract |
| `tender_scraper/downloads.py` | Verifying, reconciling and extracting downloaded archives |
| `tender_scraper/db.py` | PostgreSQL schema, tender records, scan history, archive hashes |
| `tender_scraper/expiry.py` | Auto-delete of tenders whose bid window has closed |
| `tender_scraper/maintenance.py` | Deleting tenders and their saved files |
| `tender_scraper/duplicates.py` | Finding possible duplicate tenders |
| `tender_scraper/file_server.py` | Local file server that makes document links clickable |
| `tender_scraper/enrich.py` | Fills search fields: EMD as a number, dates, embeddings, sectors |
| `tender_scraper/sectors.py` | Sector list, Claude categorization and the local fallbacks |
| `tender_scraper/semantic.py` | Smart search: local title embeddings and ranking |
| `tender_scraper/facts.py` | Key facts (eligibility, turnover, experience, completion) read from tender PDFs by AI |
| `tender_scraper/llm.py` | Sends structured requests to Gemini, Groq or Claude, whichever has a key |
| `tender_scraper/alerts.py` | Saved searches, new-match tracking and email alerts |
| `tests/` | Unit tests (`pytest`) |
| `requirements.txt` | Python packages |
| `.env.example` | Template for your local `.env` database settings |

## Categories and smart search

After every scan (and when you press **Categorize & index now** in the sidebar) the app:

1. Saves EMD as a number and the published and closing dates as real dates, so the dashboard can filter by EMD band and closing window.
2. Indexes each title with a small local model (`BAAI/bge-small-en-v1.5`, downloaded once, about 130 MB) so **Smart search** finds tenders by meaning. A search for "solar street lights" also finds "supply of LED luminaires with PV panels". Exact words and tender IDs still rank first.
3. Gives each tender a sector, such as Civil Works & Construction or IT, Software & Telecom. With `GEMINI_API_KEY` or `GROQ_API_KEY` in `.env`, an AI model picks the sector (Groq first, then Gemini; Claude also works with `ANTHROPIC_API_KEY`). Without a key, the app copies the sector of the most similar tenders the AI already labelled, or falls back to keyword rules. Edit `SECTOR_KEYWORDS` in `tender_scraper/sectors.py` to change the sector list.

The AI model is only called for tenders that have no sector yet, so each tender is sent once. **Re-check local categories with AI** redoes the ones that were labelled locally.

## Document facts

When an AI key is set, the app also reads the text of each downloaded tender's documents (notice first, then the tender document) and pulls out what a bidder needs: a short summary, minimum turnover, similar work experience, completion period, other eligibility rules, documents to submit, EMD exemptions, payment terms and conditions to watch out for. They show in the **Key facts** column, in **Tender facts from documents** below the table, and the search box matches them too. Two filters use them: **My annual turnover** hides tenders asking for more, and **Finish within** hides longer jobs. Tenders whose documents haven't been read are always shown.

Gemini reads documents first because long documents fit its context; Groq's free tier gets the first 24,000 characters. Up to 25 tenders are read after each scan (`TENDER_FACTS_PER_RUN`). Scanned PDFs have no text and are skipped.

## Saved searches and alerts

Set up a search and filters, then press **Save this search**. Tenders found later that match it are listed under **Saved searches** at the top of the dashboard after every scan. Add an email address and the SMTP settings in `.env` (see `.env.example`) to get the new matches by email as well.

Run the tests with `pytest`.

Run the app from the repository folder so `tender_downloads/` and `.env` are found there.

Downloaded documents go in `tender_downloads/`, which is created locally and not stored in git.
