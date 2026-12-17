"""Settings read from the environment (or a local .env file)."""

import os
import shutil

import pytesseract

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Database settings come from environment variables (or a local .env file).
# Copy .env.example to .env and fill in your own values.
DB_CONFIG = {
    "dbname": os.getenv("DB_NAME", "tenders_db"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", ""),
    "host": os.getenv("DB_HOST", "localhost"),
    "port": os.getenv("DB_PORT", "5432"),
}

# Run the scraper's Chromium without a window (set SCRAPER_HEADLESS=false to see it).
HEADLESS = os.getenv("SCRAPER_HEADLESS", "true").strip().lower() not in ("0", "false", "no", "off")
# Seconds to pause between tenders. The portal asks for an extra CAPTCHA
# ("Maximum limit reached") when pages are opened too quickly.
TENDER_DELAY = float(os.getenv("SCRAPER_TENDER_DELAY", "4"))

# Save every CAPTCHA the scraper answers (image, guess, accepted or not) into
# captcha_dataset/ so solve rates can be measured and a model trained later.
SAVE_CAPTCHAS = os.getenv("SCRAPER_SAVE_CAPTCHAS", "false").strip().lower() in ("1", "true", "yes", "on")
CAPTCHA_DATASET_DIR = os.path.abspath(os.getenv("SCRAPER_CAPTCHA_DIR", "captcha_dataset"))

# Folder where every tender's PDFs/zip live (the "hard drive" location).
DOWNLOAD_DIR = os.path.abspath(os.getenv("DOWNLOAD_DIR", "tender_downloads"))

# Tiny background HTTP server that serves DOWNLOAD_DIR so stored links are
# clickable straight from the browser. FILE_SERVER_HOST is the name the links
# use; FILE_SERVER_BIND is the address it listens on (0.0.0.0 in Docker).
FILE_SERVER_HOST = os.getenv("FILE_SERVER_HOST", "localhost")
FILE_SERVER_PORT = int(os.getenv("FILE_SERVER_PORT", "8503"))
FILE_SERVER_BIND = os.getenv("FILE_SERVER_BIND", FILE_SERVER_HOST)

# Point pytesseract at the tesseract binary (brew install on macOS).
_tess = shutil.which("tesseract") or "/opt/homebrew/bin/tesseract"
if os.path.exists(_tess):
    pytesseract.pytesseract.tesseract_cmd = _tess
