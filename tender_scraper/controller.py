"""Background scraper controller (Start / Stop and scheduled scans)."""

import json
import os
import time
import threading
import collections
from datetime import datetime

import streamlit as st

from .db import finish_scrape_run, init_db, start_scrape_run
from .enrich import run_enrichment
from .scraper import run_scraper

# What to scan (portals, tender types, categories, product categories). Saved
# next to the app so automatic scans keep the same choices after a restart.
SCAN_SETTINGS_FILE = os.path.abspath("scan_settings.json")
DEFAULT_SCAN_SETTINGS = {"portals": [], "types": ["Open Tender"], "categories": [], "products": []}


def load_scan_settings():
    try:
        with open(SCAN_SETTINGS_FILE) as f:
            data = json.load(f)
        return {key: list(data.get(key) or []) for key in DEFAULT_SCAN_SETTINGS}
    except (OSError, ValueError):
        return {key: list(value) for key, value in DEFAULT_SCAN_SETTINGS.items()}


def save_scan_settings(settings):
    with open(SCAN_SETTINGS_FILE, "w") as f:
        json.dump(settings, f, indent=2)


# --------------------------------------------------------------------------- #
# Background scraper controller (Start / Stop from the browser)
# --------------------------------------------------------------------------- #
class ScraperController:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._logs = collections.deque(maxlen=500)
        self._lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._active = False
        self._auto_enabled = False
        self._auto_interval_minutes = 60
        self._next_auto_run_ts = None
        self._scheduler_wakeup = threading.Event()
        self._shutdown = threading.Event()
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._scheduler_thread.start()
        self.last_result = None
        self.last_finished_at = None
        self.last_error = None
        self._scan_settings = load_scan_settings()

    @property
    def scan_settings(self):
        with self._state_lock:
            return {key: list(value) for key, value in self._scan_settings.items()}

    def configure_scan(self, settings):
        """Choose what the next scans search for (also saved to disk)."""
        clean = {key: list(settings.get(key) or []) for key in DEFAULT_SCAN_SETTINGS}
        with self._state_lock:
            changed = clean != self._scan_settings
            self._scan_settings = clean
        if changed:
            try:
                save_scan_settings(clean)
            except OSError:
                pass

    @property
    def auto_enabled(self):
        with self._state_lock:
            return self._auto_enabled

    @property
    def auto_interval_minutes(self):
        with self._state_lock:
            return self._auto_interval_minutes

    @property
    def next_auto_run_at(self):
        with self._state_lock:
            stamp = self._next_auto_run_ts
        return datetime.fromtimestamp(stamp) if stamp else None

    def configure_auto_detection(self, enabled, interval_minutes=60):
        interval_minutes = max(15, int(interval_minutes))
        enabled = bool(enabled)
        with self._state_lock:
            was_enabled = self._auto_enabled
            old_interval = self._auto_interval_minutes
            self._auto_enabled = enabled
            self._auto_interval_minutes = interval_minutes
            if not enabled:
                self._next_auto_run_ts = None
            elif not was_enabled:
                # Run a first scan immediately when the feature is enabled.
                self._next_auto_run_ts = time.time()
            elif old_interval != interval_minutes:
                self._next_auto_run_ts = time.time() + interval_minutes * 60
        self._scheduler_wakeup.set()

    def _scheduler_loop(self):
        while not self._shutdown.is_set():
            self._scheduler_wakeup.wait(timeout=1.0)
            self._scheduler_wakeup.clear()
            with self._state_lock:
                enabled = self._auto_enabled
                due_at = self._next_auto_run_ts
            if not enabled or due_at is None or time.time() < due_at:
                continue
            if self.is_running():
                continue
            with self._state_lock:
                # Claim the scheduled start so only this thread can trigger it.
                if not self._auto_enabled or self._next_auto_run_ts != due_at:
                    continue
                self._next_auto_run_ts = None
            if not self.start(automatic=True):
                with self._state_lock:
                    if self._auto_enabled and self._next_auto_run_ts is None:
                        self._next_auto_run_ts = time.time() + 60

    def log(self, msg):
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{stamp}] {msg}")

    def get_logs(self):
        with self._lock:
            return list(self._logs)

    def is_running(self):
        with self._state_lock:
            return self._active

    def start(self, automatic=False):
        with self._state_lock:
            if self._active:
                return False
            self._stop.clear()
            self._active = True
            self._thread = threading.Thread(
                target=self._run, args=(bool(automatic),), daemon=True
            )
            worker = self._thread
        if not automatic:
            with self._lock:
                self._logs.clear()
        self.log(" Scheduled new-tender detection started." if automatic else " Scraper started.")
        worker.start()
        return True

    def stop(self):
        if self.is_running():
            self._stop.set()
            self.log(" Stop requested — finishing the current item, then shutting down...")

    def _run(self, automatic=False):
        trigger_source = "automatic" if automatic else "manual"
        run_id = None
        new_count = 0
        status = "failed"
        error_message = None
        try:
            init_db()
            try:
                run_id = start_scrape_run(trigger_source)
            except Exception as db_exc:
                self.log(f" Could not write scan history: {db_exc}")

            new_count = run_scraper(self.log, self._stop, self.scan_settings)
            self.last_result = new_count
            status = "stopped" if self._stop.is_set() else "completed"
            if self._stop.is_set():
                self.log(f" Stopped. Added {new_count} new tender(s) before stopping.")
            else:
                self.log(f" Scraping complete. Added {new_count} new tender(s).")
        except Exception as exc:
            error_message = str(exc)
            self.last_error = error_message
            self.log(f" Scraper crashed: {exc}")
        finally:
            if run_id is not None:
                try:
                    finish_scrape_run(run_id, status, new_count, error_message)
                except Exception as exc:
                    self.log(f" Could not update scan history: {exc}")
            # Categorize and index whatever this scan saved, even after a crash
            # or Stop, so new tenders are searchable straight away.
            try:
                self.log(" Categorizing and indexing tenders for search...")
                run_enrichment(self.log)
            except Exception as exc:
                self.log(f" AI enrichment failed: {exc}")
            with self._state_lock:
                self._active = False
                self.last_finished_at = datetime.now()
                if self._auto_enabled:
                    self._next_auto_run_ts = time.time() + self._auto_interval_minutes * 60
                else:
                    self._next_auto_run_ts = None
            self._scheduler_wakeup.set()


@st.cache_resource
def get_controller():
    return ScraperController()
