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
| `str.py` | Main app: dashboard, database, scraper, downloads, duplicate checks |
| `harvester.py` | Collects CAPTCHA samples for training |
| `label_captchas.py` | Streamlit tool to label collected CAPTCHAs |
| `cleanup.py` | Cleans up the CAPTCHA dataset |
| `generate_dataset.py` | Generates synthetic CAPTCHA images |
| `train_captcha_model.py` | Trains the CAPTCHA model and exports ONNX |
| `captcha_training_guide.md` | Notes on the CAPTCHA training workflow |

`tender_downloads/`, `captcha_dataset/` and model files (`*.pth`, `*.onnx`) are created locally and are not stored in git.
