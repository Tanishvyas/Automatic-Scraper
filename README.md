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
| `str.py` | The whole app: dashboard, database, scraper, downloads, duplicate checks |
| `requirements.txt` | Python packages |
| `.env.example` | Template for your local `.env` database settings |

Downloaded documents go in `tender_downloads/`, which is created locally and not stored in git.
