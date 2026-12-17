"""HTTP API for the dashboard (FastAPI).

The React app in ``frontend/`` talks to these endpoints. They are thin
wrappers over the same modules the scraper uses, so the scraper, search and AI
code know nothing about the web layer. The built frontend is served from
``tender_scraper/web/`` at ``/``.
"""

import contextlib
import datetime as _dt
import decimal
import math
import os
import threading
import time
import urllib.parse

import numpy as np
import pandas as pd
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import create_engine

from . import alerts, enrich, facts, llm, portal, sectors, semantic
from .config import DB_CONFIG, DOWNLOAD_DIR, FILE_SERVER_HOST, FILE_SERVER_PORT
from .controller import DEFAULT_SCAN_SETTINGS, get_controller
from .db import (
    backfill_missing_document_hashes,
    count_recent_tenders,
    init_db,
    load_duplicate_document_hashes,
    load_recent_scrape_runs,
)
from .downloads import extract_archive, extracted_folder_for, migrate_extract_existing, reconcile_existing_downloads
from .duplicates import find_tender_duplicate_candidates
from .expiry import cleanup_expired_tenders
from .file_server import start_file_server
from .maintenance import delete_tender_records
from .search import CLOSING_WINDOWS, EMD_BANDS, filter_tenders

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
NO_AI_KEY = "No AI model is set up. Add GEMINI_API_KEY or GROQ_API_KEY to .env and restart."
AUTO_INTERVALS = [15, 30, 60, 120, 240, 360]
ARCHIVE_EXTENSIONS = {".rar", ".7z", ".zip"}
SOURCE_LABELS = {"llm": "AI model", "similar": "Similar tenders", "rules": "Keywords"}

# Columns never sent to the browser (large or internal).
HIDDEN_COLUMNS = {"embedding", "embedding_model"}

_startup = {"auto_removed": 0, "done": False}


@contextlib.asynccontextmanager
async def _lifespan(_app):
    run_startup_tasks()
    yield


app = FastAPI(title="Tender Scraper", docs_url="/api/docs", openapi_url="/api/openapi.json",
              lifespan=_lifespan)


# --------------------------------------------------------------------------- #
# Startup and shared helpers
# --------------------------------------------------------------------------- #
def run_startup_tasks():
    """File server, schema, download reconciliation and expiry, once per process."""
    if _startup["done"]:
        return
    _startup["done"] = True
    start_file_server()
    for step in (init_db, reconcile_existing_downloads, migrate_extract_existing):
        try:
            step()
        except Exception:
            pass
    try:
        _startup["auto_removed"] = cleanup_expired_tenders()
    except Exception:
        _startup["auto_removed"] = 0


def _jsonable(value):
    """Convert pandas/numpy/decimal values into plain JSON values."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, np.ndarray):
        return [_jsonable(v) for v in value.tolist()]
    if isinstance(value, (pd.Timestamp, _dt.datetime, _dt.date)):
        if isinstance(value, pd.Timestamp) and pd.isna(value):
            return None
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _records(frame, columns=None):
    if frame is None or frame.empty:
        return []
    if columns is not None:
        frame = frame[[c for c in columns if c in frame.columns]]
    frame = frame[[c for c in frame.columns if c not in HIDDEN_COLUMNS]]
    return [{k: _jsonable(v) for k, v in row.items()} for row in frame.to_dict(orient="records")]


class _TenderCache:
    """Keeps the tender table in memory for a few seconds between requests."""

    TTL = 4.0

    def __init__(self):
        self._lock = threading.Lock()
        self._frame = None
        self._loaded_at = 0.0
        self._engine = None

    def _get_engine(self):
        if self._engine is None:
            pwd = f":{urllib.parse.quote(DB_CONFIG['password'])}" if DB_CONFIG["password"] else ""
            uri = (f"postgresql+psycopg2://{urllib.parse.quote(DB_CONFIG['user'])}{pwd}"
                   f"@{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['dbname']}")
            self._engine = create_engine(uri, pool_pre_ping=True)
        return self._engine

    def get(self):
        with self._lock:
            if self._frame is not None and time.time() - self._loaded_at < self.TTL:
                return self._frame
            try:
                frame = pd.read_sql("SELECT * FROM tenders ORDER BY published_date DESC", self._get_engine())
            except Exception as exc:
                if 'relation "tenders" does not exist' in str(exc):
                    try:
                        init_db.clear()
                        init_db()
                    except Exception:
                        pass
                frame = pd.DataFrame()
            self._frame = frame
            self._loaded_at = time.time()
            return frame

    def invalidate(self):
        with self._lock:
            self._frame = None


tenders_cache = _TenderCache()
_embedding_cache = {}


def _query_embedding(query):
    if query not in _embedding_cache:
        if len(_embedding_cache) > 200:
            _embedding_cache.clear()
        _embedding_cache[query] = semantic.embed_texts([query], is_query=True)[0]
    return _embedding_cache[query]


def _safe_path(relative):
    """Resolve a path under DOWNLOAD_DIR, refusing anything outside it."""
    root = os.path.realpath(DOWNLOAD_DIR)
    target = os.path.realpath(os.path.join(root, (relative or "").lstrip("/")))
    if target != root and not target.startswith(root + os.sep):
        raise HTTPException(status_code=400, detail="Path is outside the downloads folder.")
    return root, target


def _relative(root, path):
    rel = os.path.relpath(path, root)
    return "" if rel == "." else rel.replace(os.sep, "/")


def file_url(relative_path, is_dir=False):
    """URL of a saved file on the local file server (handles .xls previews)."""
    parts = [urllib.parse.quote(p) for p in relative_path.split("/") if p]
    url = f"http://{FILE_SERVER_HOST}:{FILE_SERVER_PORT}/" + "/".join(parts)
    return url + "/" if is_dir else url


# --------------------------------------------------------------------------- #
# Background jobs (AI enrichment, archive hashing)
# --------------------------------------------------------------------------- #
class _Jobs:
    """Runs one slow maintenance job at a time so requests return straight away."""

    def __init__(self):
        self._lock = threading.Lock()
        self.current = None  # {"name", "started_at", "finished_at", "running", "result", "error"}

    def start(self, name, func):
        with self._lock:
            if self.current and self.current["running"]:
                return False
            self.current = {"name": name, "running": True, "started_at": _dt.datetime.now().isoformat(),
                            "finished_at": None, "result": None, "error": None}
            job = self.current

        def run():
            try:
                job["result"] = _jsonable(func())
            except Exception as exc:
                job["error"] = str(exc)
            finally:
                job["running"] = False
                job["finished_at"] = _dt.datetime.now().isoformat()
                tenders_cache.invalidate()

        threading.Thread(target=run, daemon=True).start()
        return True

    def snapshot(self):
        with self._lock:
            return dict(self.current) if self.current else None


jobs = _Jobs()


# --------------------------------------------------------------------------- #
# Scanner: status, start/stop, automatic checks, what to scan
# --------------------------------------------------------------------------- #
class AutoSettings(BaseModel):
    enabled: bool
    interval_minutes: int = 60


class ScanSettings(BaseModel):
    portals: list[str] = Field(default_factory=list)
    types: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    products: list[str] = Field(default_factory=list)


def _search_count(settings):
    count = len(portal.search_plan(settings["types"], settings["categories"], settings["products"]))
    return count * max(1, len(settings["portals"]))


@app.get("/api/meta")
def meta():
    """Options for every picker, and which optional features are installed."""
    return {
        "portals": list(portal.PORTALS),
        "tender_types": portal.TENDER_TYPES,
        "tender_categories": portal.TENDER_CATEGORIES,
        "product_categories": portal.PRODUCT_CATEGORIES,
        "scan_defaults": DEFAULT_SCAN_SETTINGS,
        "closing_windows": list(CLOSING_WINDOWS),
        "emd_bands": list(EMD_BANDS),
        "sectors": sectors.SECTORS,
        "auto_intervals": AUTO_INTERVALS,
        "llm_available": sectors.llm_available(),
        "ai_sectors": llm.describe("sectors"),
        "ai_facts": llm.describe("facts"),
        "facts_available": llm.available("facts"),
        "embeddings_available": semantic.embeddings_available(),
        "file_server": file_url("", is_dir=True),
    }


@app.get("/api/status")
def status(log_lines: int = 300):
    controller = get_controller()
    settings = controller.scan_settings
    next_run = controller.next_auto_run_at
    last_run = None
    try:
        runs = load_recent_scrape_runs(1)
        if not runs.empty:
            last_run = _records(runs)[0]
    except Exception:
        pass
    return {
        "running": controller.is_running(),
        "auto": {
            "enabled": controller.auto_enabled,
            "interval_minutes": controller.auto_interval_minutes,
            "next_run": next_run.isoformat() if next_run else None,
        },
        "scan_settings": settings,
        "searches_per_scan": _search_count(settings),
        "last_run": last_run,
        "job": jobs.snapshot(),
        "logs": controller.get_logs()[-max(1, min(log_lines, 500)):],
        "auto_removed_on_start": _startup["auto_removed"],
    }


@app.post("/api/scan/start")
def scan_start():
    started = get_controller().start()
    return {"started": started}


@app.post("/api/scan/stop")
def scan_stop():
    get_controller().stop()
    return {"stopping": True}


@app.put("/api/auto")
def set_auto(body: AutoSettings):
    if body.interval_minutes not in AUTO_INTERVALS:
        raise HTTPException(status_code=400, detail="Unsupported interval.")
    get_controller().configure_auto_detection(body.enabled, body.interval_minutes)
    return status()


@app.put("/api/scan-settings")
def set_scan_settings(body: ScanSettings):
    allowed = {
        "portals": set(portal.PORTALS),
        "types": set(portal.TENDER_TYPES),
        "categories": set(portal.TENDER_CATEGORIES),
        "products": set(portal.PRODUCT_CATEGORIES),
    }
    clean = {key: [v for v in getattr(body, key) if v in allowed[key]] for key in allowed}
    controller = get_controller()
    controller.configure_scan(clean)
    settings = controller.scan_settings
    return {"scan_settings": settings, "searches_per_scan": _search_count(settings)}


@app.get("/api/runs")
def runs(limit: int = 20):
    try:
        return _records(load_recent_scrape_runs(max(1, min(limit, 200))))
    except Exception:
        return []


# --------------------------------------------------------------------------- #
# Tenders: stats, search, details
# --------------------------------------------------------------------------- #
@app.get("/api/stats")
def stats():
    df = tenders_cache.get()
    if df.empty:
        return {"total": 0, "organisations": 0, "tender_types": 0, "downloads_to_retry": 0,
                "new_24h": 0, "facts_read": 0, "sectors": [], "sector_sources": []}
    retry = 0
    if "download_status" in df.columns:
        retry = int(df["download_status"].fillna("pending").isin(["pending", "downloading", "failed"]).sum())
    try:
        new_24h = count_recent_tenders(24)
    except Exception:
        new_24h = 0
    sector_counts, source_counts = [], []
    if "sector" in df.columns:
        counts = df["sector"].fillna("Not yet categorized").value_counts()
        sector_counts = [{"name": k, "count": int(v)} for k, v in counts.items()]
    if "sector_source" in df.columns:
        sources = df["sector_source"].map(SOURCE_LABELS).fillna("Not yet").value_counts()
        source_counts = [{"name": k, "count": int(v)} for k, v in sources.items()]
    facts_read = int((df["facts_status"] == "done").sum()) if "facts_status" in df.columns else 0
    return {
        "facts_read": facts_read,
        "total": int(len(df)),
        "organisations": int(df["organisation_chain"].nunique()),
        "tender_types": int(df["tender_type"].nunique()),
        "downloads_to_retry": retry,
        "new_24h": int(new_24h),
        "sectors": sector_counts,
        "sector_sources": source_counts,
    }


class TenderQuery(BaseModel):
    query: str = ""
    smart: bool = True
    strictness: float = 0.55
    organisation: str = "All"
    sectors: list[str] = Field(default_factory=list)
    category: str = "All"
    closing: str = "Any time"
    emd: str = "Any"
    my_turnover: float | None = None  # rupees
    max_months: int | None = None
    sort: str | None = None
    descending: bool = True
    offset: int = 0
    limit: int = 50


LIST_COLUMNS = [
    "match_score", "tender_id", "title", "sector", "sector_source", "organisation_chain",
    "emd_value", "emd_amount", "tender_value", "closes_at", "bid_submission_end_date",
    "tender_category", "product_category", "location", "tender_type", "reference_number",
    "published_date", "published_at", "first_seen_at", "download_status", "pdf_url",
    "facts_summary", "facts_status", "min_turnover", "completion_months",
]


def _filters(q):
    """The TenderQuery as filter_tenders keyword arguments (also what a saved search stores)."""
    return {
        "smart": bool(q.smart), "org": q.organisation, "sector_choice": list(q.sectors),
        "portal_category": q.category, "closing": q.closing, "emd_band": q.emd,
        "strictness": float(max(0.3, min(q.strictness, 0.9))),
        "my_turnover": q.my_turnover or None, "max_months": q.max_months or None,
    }


@app.post("/api/tenders/query")
def query_tenders(q: TenderQuery):
    df = tenders_cache.get()
    facets = {"organisations": [], "categories": [], "sectors": []}
    if df.empty:
        return {"total_all": 0, "total": 0, "rows": [], "smart_used": False, "warning": None, **facets}

    facets["organisations"] = sorted(df["organisation_chain"].dropna().unique().tolist())
    if "tender_category" in df.columns:
        facets["categories"] = sorted(c for c in df["tender_category"].dropna().unique() if c != "N/A")
    if "sector" in df.columns:
        facets["sectors"] = [s for s in sectors.SECTORS if (df["sector"] == s).any()]

    text = q.query.strip()
    has_embeddings = "embedding" in df.columns and df["embedding"].notna().any()
    smart = q.smart and has_embeddings and semantic.embeddings_available()
    warning = None
    query_embedding = None
    if smart and text:
        try:
            query_embedding = _query_embedding(text)
        except Exception as exc:
            warning = f"Smart search unavailable, using exact words: {exc}"

    filters = _filters(q)
    filters["smart"] = smart
    out = filter_tenders(df, text, query_embedding=query_embedding, **filters)
    if q.sort and q.sort in out.columns:
        key = q.sort
        if key in ("emd_value", "match_score"):
            values = pd.to_numeric(out[key], errors="coerce")
        elif key in ("closes_at", "published_at", "first_seen_at"):
            values = pd.to_datetime(out[key], errors="coerce", utc=True)
        else:
            values = out[key].astype(str).str.casefold()
        out = out.assign(_sort=values).sort_values(
            "_sort", ascending=not q.descending, na_position="last", kind="stable"
        ).drop(columns="_sort")

    total = int(len(out))
    limit = max(1, min(q.limit, 500))
    page = out.iloc[max(0, q.offset): max(0, q.offset) + limit]
    return {
        "total_all": int(len(df)),
        "total": total,
        "rows": _records(page, LIST_COLUMNS),
        "smart_used": query_embedding is not None,
        "smart_ready": bool(has_embeddings and semantic.embeddings_available()),
        "warning": warning,
        **facets,
    }


@app.get("/api/tender")
def tender_detail(id: str = Query(..., min_length=1)):
    df = tenders_cache.get()
    if df.empty:
        raise HTTPException(status_code=404, detail="Tender not found.")
    match = df[df["tender_id"].astype(str) == id]
    if match.empty:
        raise HTTPException(status_code=404, detail="Tender not found.")
    row = _records(match)[0]
    root = os.path.realpath(DOWNLOAD_DIR)
    folder = None
    path = row.get("pdf_path")
    if path:
        real = os.path.realpath(path)
        if real.startswith(root + os.sep) and os.path.isdir(real):
            docs = os.path.join(real, "documents")
            folder = _relative(root, docs if os.path.isdir(docs) else real)
    row["documents_folder"] = folder
    row.pop("pdf_path", None)
    return row


# --------------------------------------------------------------------------- #
# Documents: browse tender folders and unpack archives
# --------------------------------------------------------------------------- #
@app.get("/api/files")
def list_files(path: str = ""):
    root, target = _safe_path(path)
    if not os.path.isdir(target):
        raise HTTPException(status_code=404, detail="Folder not found.")
    entries = []
    names = sorted(os.listdir(target), key=lambda n: (not os.path.isdir(os.path.join(target, n)), n.casefold()))
    for name in names:
        if name.startswith("."):
            continue
        full = os.path.join(target, name)
        rel = _relative(root, full)
        if os.path.isdir(full):
            entries.append({"name": name, "path": rel, "kind": "folder", "size": None,
                            "url": file_url(rel, is_dir=True)})
            continue
        ext = os.path.splitext(name)[1].lower()
        entry = {"name": name, "path": rel, "kind": "file", "ext": ext.lstrip("."),
                 "size": os.path.getsize(full), "url": file_url(rel)}
        if ext in ARCHIVE_EXTENSIONS:
            entry["kind"] = "archive"
            unpacked = extracted_folder_for(full)
            entry["unpacked"] = _relative(root, unpacked) if os.path.isdir(unpacked) else None
        entries.append(entry)
    parent = None if target == root else _relative(root, os.path.dirname(target))
    return {"path": _relative(root, target), "parent": parent, "entries": entries,
            "url": file_url(_relative(root, target), is_dir=True)}


@app.post("/api/files/unpack")
def unpack(path: str = Body(..., embed=True)):
    root, target = _safe_path(path)
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="Archive not found.")
    folder = extract_archive(target)
    if not folder or not os.path.isdir(folder):
        raise HTTPException(
            status_code=422,
            detail="This archive could not be unpacked. It may be password protected or damaged. "
                   "Installing unar (brew install unar) opens more kinds of RAR files.",
        )
    return {"folder": _relative(root, folder)}


# --------------------------------------------------------------------------- #
# Document facts (read by the AI model) and saved searches
# --------------------------------------------------------------------------- #
@app.post("/api/facts/refresh")
def facts_refresh():
    if not llm.available("facts"):
        raise HTTPException(status_code=400, detail=NO_AI_KEY)
    log = get_controller().log
    started = jobs.start("Reading document facts", lambda: facts.refresh_facts(log))
    if not started:
        raise HTTPException(status_code=409, detail="Another job is still running.")
    return {"started": True}


@app.post("/api/facts/retry-failed")
def facts_retry_failed():
    count = facts.reset_facts("failed")
    tenders_cache.invalidate()
    return {"reset": int(count or 0)}


class SaveSearch(BaseModel):
    name: str = ""
    email: str | None = None
    search: TenderQuery


@app.get("/api/saved-searches")
def saved_searches():
    try:
        return {"searches": _records(pd.DataFrame(alerts.list_saved_searches())),
                "smtp_configured": alerts.smtp_configured()}
    except Exception as exc:
        return {"searches": [], "smtp_configured": alerts.smtp_configured(), "error": str(exc)}


@app.post("/api/saved-searches")
def create_saved_search(body: SaveSearch):
    query = body.search.query.strip()
    if not (body.name.strip() or query):
        raise HTTPException(status_code=400, detail="Give the search a name.")
    search_id = alerts.create_saved_search(body.name, query, _filters(body.search), body.email)
    return {"id": _jsonable(search_id)}


@app.get("/api/saved-searches/{search_id}/new")
def saved_search_new(search_id: int):
    return _records(alerts.new_matches(search_id))


@app.post("/api/saved-searches/{search_id}/seen")
def saved_search_seen(search_id: int):
    alerts.mark_seen(search_id)
    return {"ok": True}


@app.delete("/api/saved-searches/{search_id}")
def saved_search_delete(search_id: int):
    alerts.delete_saved_search(search_id)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Insights and data tools
# --------------------------------------------------------------------------- #
@app.get("/api/recent")
def recent(days: int = 7):
    df = tenders_cache.get()
    if df.empty or "first_seen_at" not in df.columns:
        return []
    first_seen = pd.to_datetime(df["first_seen_at"], errors="coerce", utc=True)
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=max(1, days))
    out = df.loc[first_seen >= cutoff].assign(first_seen_at=first_seen)
    out = out.sort_values("first_seen_at", ascending=False)
    return _records(out, ["first_seen_at", "tender_id", "reference_number", "title",
                          "organisation_chain", "sector", "download_status"])


@app.get("/api/duplicates")
def duplicates():
    return _records(find_tender_duplicate_candidates(tenders_cache.get()))


@app.get("/api/archive-duplicates")
def archive_duplicates():
    try:
        return _records(load_duplicate_document_hashes())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not check archive hashes: {exc}")


@app.post("/api/archive-hashes")
def hash_archives():
    started = jobs.start("Hashing saved archives", lambda: backfill_missing_document_hashes(500))
    if not started:
        raise HTTPException(status_code=409, detail="Another job is still running.")
    return {"started": True}


@app.post("/api/maintenance/purge-expired")
def purge_expired():
    removed = cleanup_expired_tenders()
    tenders_cache.invalidate()
    return {"removed": removed}


@app.post("/api/ai/enrich")
def ai_enrich():
    log = get_controller().log
    started = jobs.start("Categorizing and indexing", lambda: enrich.run_enrichment(log))
    if not started:
        raise HTTPException(status_code=409, detail="Another job is still running.")
    return {"started": True}


@app.post("/api/ai/relabel")
def ai_relabel():
    if not sectors.llm_available():
        raise HTTPException(status_code=400, detail=NO_AI_KEY)
    log = get_controller().log

    def relabel():
        enrich.reset_sectors("rules")
        enrich.reset_sectors("similar")
        return enrich.run_enrichment(log)

    started = jobs.start("Re-checking categories with AI", relabel)
    if not started:
        raise HTTPException(status_code=409, detail="Another job is still running.")
    return {"started": True}


class DeleteRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)
    all: bool = False
    confirm: str = ""


@app.post("/api/tenders/delete")
def delete_tenders(body: DeleteRequest):
    if body.all:
        if body.confirm != "DELETE ALL":
            raise HTTPException(status_code=400, detail='Type "DELETE ALL" to confirm.')
        removed = delete_tender_records(None)
    else:
        if not body.ids:
            raise HTTPException(status_code=400, detail="No tenders selected.")
        removed = delete_tender_records(body.ids)
    tenders_cache.invalidate()
    return {"removed": removed}


# --------------------------------------------------------------------------- #
# Frontend
# --------------------------------------------------------------------------- #
if os.path.isdir(os.path.join(WEB_DIR, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(WEB_DIR, "assets")), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
def spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404)
    candidate = os.path.realpath(os.path.join(WEB_DIR, full_path))
    if full_path and candidate.startswith(os.path.realpath(WEB_DIR) + os.sep) and os.path.isfile(candidate):
        return FileResponse(candidate)
    index = os.path.join(WEB_DIR, "index.html")
    if not os.path.isfile(index):
        raise HTTPException(status_code=503, detail="Frontend not built. Run: cd frontend && npm install && npm run build")
    return FileResponse(index)
