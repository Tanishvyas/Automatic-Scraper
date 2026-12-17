# Tender scraper: FastAPI + React dashboard, Playwright scraper, CAPTCHA solver.
# Build:  docker compose build      Run: docker compose up
#
# Microsoft's Playwright image already has Chromium and every library it needs.
# Keep its version equal to playwright in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

# Tools the app shells out to: Tesseract (CAPTCHA fallback) and archive
# unpackers for .rar/.7z tender bundles (bsdtar, unar, 7z).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tesseract-ocr libarchive-tools unar p7zip-full \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PIP_BREAK_SYSTEM_PACKAGES=1 PIP_NO_CACHE_DIR=1

# PyTorch (used by sentence-transformers for smart search) from the CPU-only
# index, so the image does not carry several GB of CUDA libraries.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install torch==2.15.0 --index-url ${TORCH_INDEX_URL}

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app.py .
COPY tender_scraper/ tender_scraper/

# Downloads, scan settings and saved CAPTCHAs are written to the working
# directory, so they all live in the /data volume.
WORKDIR /data
ENV APP_HOST=0.0.0.0 \
    APP_OPEN_BROWSER=false \
    FILE_SERVER_BIND=0.0.0.0 \
    SCRAPER_HEADLESS=true \
    HF_HOME=/data/.cache/huggingface \
    PYTHONUNBUFFERED=1

EXPOSE 8000 8503
CMD ["python3", "/app/app.py"]
