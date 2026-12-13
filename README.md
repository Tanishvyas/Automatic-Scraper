# Automatic Scraper: Tender Scraping and Document Management

A Python app that collects tender listings from a procurement portal with Playwright, stores metadata in PostgreSQL, downloads and verifies the tender documents into `tender_downloads/`, and shows everything in a Streamlit dashboard.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
cp .env.example .env             # then put your PostgreSQL settings in .env
streamlit run str.py
```

PostgreSQL must be running and the database named in `.env` must exist. The app creates its tables on start. `pytesseract` also needs the Tesseract program installed on your system.

## Files

| File | Purpose |
| --- | --- |
| `str.py` | Entry point for `streamlit run str.py` |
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
| `requirements.txt` | Python packages |
| `.env.example` | Template for your local `.env` database settings |

Run the app from the repository folder so `tender_downloads/` and `.env` are found there.

Downloaded documents go in `tender_downloads/`, which is created locally and not stored in git.
