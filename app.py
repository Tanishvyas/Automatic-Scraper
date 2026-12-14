"""Entry point: ``python app.py`` starts the dashboard at http://localhost:8000.

The web server (FastAPI) lives in ``tender_scraper/api.py`` and serves the
React app built from ``frontend/`` into ``tender_scraper/web/``.
Set APP_PORT to use another port, or APP_OPEN_BROWSER=false to not open a tab.
"""

import os
import threading
import webbrowser

import uvicorn

HOST = os.getenv("APP_HOST", "127.0.0.1")
PORT = int(os.getenv("APP_PORT", "8000"))


def _open_browser():
    if os.getenv("APP_OPEN_BROWSER", "true").strip().lower() not in ("0", "false", "no", "off"):
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()


if __name__ == "__main__":
    print(f"Tender dashboard: http://localhost:{PORT}  (Ctrl+C to stop)")
    _open_browser()
    uvicorn.run("tender_scraper.api:app", host=HOST, port=PORT, log_level="warning")
