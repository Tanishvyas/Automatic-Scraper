"""Streamlit dashboard: sidebar controls and the tender data views."""

import time

import pandas as pd
import streamlit as st
from sqlalchemy import create_engine

from .config import DB_CONFIG
from .controller import get_controller
from .db import (
    backfill_missing_document_hashes,
    count_recent_tenders,
    init_db,
    load_duplicate_document_hashes,
    load_recent_scrape_runs,
)
from .downloads import migrate_extract_existing, reconcile_existing_downloads
from .duplicates import find_tender_duplicate_candidates
from . import alerts, enrich, facts, llm, portal, sectors, semantic
from .search import CLOSING_WINDOWS, EMD_BANDS, filter_tenders
from .expiry import cleanup_expired_tenders
from .file_server import start_file_server
from .maintenance import delete_tender_records


def run_startup_tasks():
    """Start the file server and run the once-per-load housekeeping.

    Returns the number of expired tenders removed on this load.
    """
    start_file_server()
    try:
        init_db()
    except Exception:
        pass

    # Reconcile legacy and interrupted downloads once per Streamlit session. This
    # prevents intact older files from being mistaken for pending downloads.
    if not st.session_state.get("_download_state_reconciled"):
        try:
            reconcile_existing_downloads()
        except Exception:
            pass
        st.session_state["_download_state_reconciled"] = True

    # Auto-delete tenders whose bid submission window has closed.
    try:
        auto_removed = cleanup_expired_tenders()
    except Exception:
        auto_removed = 0

    # One-time per session: extract zips of already-scraped tenders so their "Open"
    # links show the individual documents.
    if not st.session_state.get("_extracted_existing"):
        try:
            migrate_extract_existing()
        except Exception:
            pass
        st.session_state["_extracted_existing"] = True

    return auto_removed


def render_sidebar(controller, auto_removed):
    """Scraper controls, maintenance and the live console."""
    with st.sidebar:
        st.header("Scraper Controls")

        st.subheader("Automatic New-Tender Detection")
        if "auto_detection_enabled" not in st.session_state:
            st.session_state["auto_detection_enabled"] = controller.auto_enabled
        if "auto_detection_interval" not in st.session_state:
            st.session_state["auto_detection_interval"] = controller.auto_interval_minutes
        auto_enabled = st.checkbox(
            "Enable automatic checks",
            key="auto_detection_enabled",
            help="Starts a scan immediately, then checks for new tenders again after each selected interval.",
        )
        interval_options = [15, 30, 60, 120, 240, 360]
        # The widget key is initialized through Session State above, so do not also
        # pass a default index. Streamlit warns when both mechanisms set its value.
        if st.session_state["auto_detection_interval"] not in interval_options:
            st.session_state["auto_detection_interval"] = 60
        interval = st.selectbox(
            "Check interval",
            options=interval_options,
            format_func=lambda minutes: f"Every {minutes} minutes",
            key="auto_detection_interval",
        )
        controller.configure_auto_detection(auto_enabled, interval)
        if controller.auto_enabled:
            next_run = controller.next_auto_run_at
            if next_run:
                st.caption(f"Next automatic scan: {next_run.strftime('%Y-%m-%d %H:%M:%S')}")
            st.caption("The scraper browser runs hidden (set SCRAPER_HEADLESS=false in .env to watch it). Automatic checks run while the Streamlit process remains running.")
        else:
            st.caption("Automatic checks are off. Use Start to run a scan manually.")

        try:
            latest_runs = load_recent_scrape_runs(1)
            if not latest_runs.empty:
                last_run = latest_runs.iloc[0]
                st.caption(
                    f"Last scan: {last_run['status']} · {int(last_run['new_tender_count'])} new · "
                    f"{str(last_run['trigger_source'])}"
                )
        except Exception:
            pass

        render_scan_choices(controller)

        running = controller.is_running()
        col_start, col_stop = st.columns(2)
        with col_start:
            if st.button(" Start", width="stretch", disabled=running):
                controller.start()
                st.rerun()
        with col_stop:
            if st.button(" Stop", width="stretch", disabled=not running):
                controller.stop()
                st.rerun()

        st.caption(f"Status: {' Running' if running else ' Idle'}")

        st.markdown("---")
        st.subheader("Maintenance")
        if st.button(" Purge expired tenders now", width="stretch"):
            removed = cleanup_expired_tenders()
            st.success(f"Removed {removed} expired tender(s).")
        st.caption(f"Auto-purge runs on every refresh (removed {auto_removed} this load).")

        st.markdown("---")
        render_ai_controls()

        st.markdown("---")
        st.subheader("Live Console")
        logs = controller.get_logs()
        display_text = "\n".join(logs[-25:]) if logs else "Idle. Press Start to begin."
        st.code(display_text, language="text")


def render_scan_choices(controller):
    """Which portals and kinds of tenders the scraper searches for."""
    st.subheader("What to scan")
    saved = controller.scan_settings
    fields = (
        ("portals", "Portals", list(portal.PORTALS), "Default: etenders.gov.in"),
        ("types", "Tender type", portal.TENDER_TYPES, "Default: Open Tender"),
        ("categories", "Tender category", portal.TENDER_CATEGORIES, "Empty = all categories"),
        ("products", "Product category", portal.PRODUCT_CATEGORIES, "Empty = all product categories"),
    )
    chosen = {}
    for key, label, options, help_text in fields:
        widget_key = f"scan_{key}"
        if widget_key not in st.session_state:
            st.session_state[widget_key] = [v for v in saved.get(key, []) if v in options]
        chosen[key] = st.multiselect(label, options, key=widget_key, help=help_text)
    controller.configure_scan(chosen)
    searches = len(portal.search_plan(chosen["types"], chosen["categories"], chosen["products"]))
    searches *= max(1, len(chosen["portals"]))
    st.caption(f"Each scan runs {searches} search(es). Every search solves one CAPTCHA.")


def render_ai_controls():
    """Sidebar status and buttons for categorization and smart search."""
    st.subheader("AI Categories & Search")
    llm_on = sectors.llm_available()
    embed_on = semantic.embeddings_available()
    st.caption(
        (f"Categories: {llm.describe('sectors')}" if llm_on
         else "Categories: local only (add GEMINI_API_KEY or GROQ_API_KEY to .env)")
        + " · "
        + ("Smart search: on" if embed_on else "Smart search: off (pip install sentence-transformers)")
    )
    st.caption("New tenders are categorized and indexed after every scan.")
    if st.button("Categorize & index now", width="stretch", key="ai_enrich_now"):
        with st.spinner("Categorizing and indexing tenders..."):
            messages = []
            summary = enrich.run_enrichment(messages.append)
        sec = summary.get("sectors") or {}
        st.success(
            f"Indexed {summary.get('embedded') or 0} tender(s); categorized "
            f"{sum(sec.values()) if sec else 0} ({sec.get('llm', 0)} by AI)."
        )
        for message in messages:
            if "failed" in message or "stopped" in message or "off" in message:
                st.warning(message.strip())
    if llm_on:
        st.caption(
            f"Document facts: {llm.describe('facts')} reads up to {facts.FACTS_PER_RUN} downloaded tenders after each scan."
        )
        if st.button("Read document facts now", width="stretch", key="ai_facts_now"):
            with st.spinner("Reading tender documents with AI..."):
                messages = []
                counts = facts.refresh_facts(messages.append)
            st.success(
                f"Read facts for {counts['read']} tender(s)"
                + (f"; {counts['no_text']} scanned PDFs had no text" if counts["no_text"] else "")
                + (f"; {counts['failed']} failed" if counts["failed"] else "") + "."
            )
            for message in messages[:5]:
                st.warning(message.strip())
        if st.button("Retry tenders whose facts failed", width="stretch", key="ai_facts_retry"):
            st.info(f"{facts.reset_facts('failed')} tender(s) will be read again.")
    else:
        st.caption("Document facts: off (add GEMINI_API_KEY or GROQ_API_KEY to .env).")
    if llm_on and st.button("Re-check local categories with AI", width="stretch", key="ai_relabel"):
        with st.spinner("Asking the AI model to categorize tenders that were labelled locally..."):
            enrich.reset_sectors("rules")
            enrich.reset_sectors("similar")
            summary = enrich.run_enrichment()
        sec = summary.get("sectors") or {}
        st.success(f"Re-categorized {sum(sec.values()) if sec else 0} tender(s).")


@st.cache_data(show_spinner=False, max_entries=200)
def _query_embedding(query):
    return semantic.embed_texts([query], is_query=True)[0]


def load_tenders():
    """Read every tender row for the dashboard (empty frame if unavailable)."""
    try:
        pwd = f":{DB_CONFIG['password']}" if DB_CONFIG['password'] else ""
        db_uri = f"postgresql+psycopg2://{DB_CONFIG['user']}{pwd}@{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['dbname']}"
        engine = create_engine(db_uri)
        df = pd.read_sql("SELECT * FROM tenders ORDER BY published_date DESC;", engine)
    except Exception as e:
        df = pd.DataFrame()
        if 'relation "tenders" does not exist' in str(e):
            init_db()
    return df


def render_save_search(query, filters, df):
    """Form that saves the current search box and filters."""
    name = st.text_input("Name", value=(query or "").strip()[:60], key="save_search_name")
    email = st.text_input(
        "Email new matches to (optional)", key="save_search_email",
        help="Needs SMTP settings in .env (see .env.example). Leave empty to see new matches here only.",
    )
    if email and not alerts.smtp_configured():
        st.caption("SMTP isn't set up yet, so new matches will only show on the dashboard for now.")
    if st.button("Save", type="primary", key="save_search_button", disabled=not (name or query)):
        try:
            alerts.create_saved_search(name, query, filters, email, df=df)
            st.success("Saved. Tenders found from now on that match it will be flagged.")
        except Exception as exc:
            st.error(f"Could not save the search: {exc}")


def render_saved_searches():
    """Saved searches with their new matches."""
    try:
        saved = alerts.list_saved_searches()
    except Exception:
        return
    if not saved:
        return
    total_new = sum(int(s["new_matches"] or 0) for s in saved)
    label = f" Saved searches ({total_new} new match{'es' if total_new != 1 else ''})"
    with st.expander(label, expanded=total_new > 0):
        for item in saved:
            new = int(item["new_matches"] or 0)
            head, act1, act2 = st.columns([4, 1, 1])
            detail = f"“{item['query']}”" if item["query"] else "filters only"
            head.markdown(
                f"**{item['name']}** · {detail} · **{new} new**"
                + (f" · emails {item['email']}" if item.get("email") else "")
            )
            if new and act1.button("Mark seen", key=f"seen_{item['id']}"):
                alerts.mark_seen(item["id"])
                st.rerun()
            if act2.button("Delete", key=f"del_search_{item['id']}"):
                alerts.delete_saved_search(item["id"])
                st.rerun()
            if new:
                st.dataframe(
                    alerts.new_matches(item["id"]), width="stretch", hide_index=True,
                    column_config={
                        "closes_at": st.column_config.DatetimeColumn("Closes", format="YYYY-MM-DD HH:mm"),
                        "facts_summary": st.column_config.TextColumn("Key facts", width="large"),
                        "pdf_url": st.column_config.LinkColumn("PDFs", display_text=" Open"),
                        "matched_at": st.column_config.DatetimeColumn("Found", format="YYYY-MM-DD HH:mm"),
                    },
                )


def _as_facts(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            import json
            return json.loads(value)
        except ValueError:
            return {}
    return {}


def render_tender_facts(filtered_df):
    """Full document facts for one tender from the current results."""
    if "facts" not in filtered_df.columns:
        return
    with_facts = filtered_df[filtered_df["facts"].notna()]
    with st.expander(f" Tender facts from documents ({len(with_facts)} in these results)"):
        if with_facts.empty:
            st.info("No facts read yet for these tenders. They are read after documents download "
                    "(needs GEMINI_API_KEY or GROQ_API_KEY in .env).")
            return
        options = {
            f"{row['tender_id']} — {str(row.get('title') or '')[:90]}": idx
            for idx, row in with_facts.iterrows()
        }
        choice = st.selectbox("Tender", list(options), key="facts_tender")
        row = with_facts.loc[options[choice]]
        f = _as_facts(row["facts"])
        st.markdown(f.get("summary") or "")
        left, right = st.columns(2)
        for column, fields in (
            (left, [("Minimum turnover", "min_annual_turnover"),
                    ("Similar work experience", "similar_work_experience"),
                    ("Completion period", "completion_period"),
                    ("Location", "work_location"),
                    ("EMD exemption", "emd_exemption")]),
            (right, [("Performance security", "performance_security"),
                     ("Payment terms", "payment_terms"),
                     ("Pre-bid meeting", "pre_bid_meeting"),
                     ("Bid validity", "bid_validity"),
                     ("Contact", "contact")]),
        ):
            for label, key in fields:
                if f.get(key):
                    column.markdown(f"**{label}:** {f[key]}")
        if f.get("joint_venture_allowed") is not None:
            st.markdown(f"**Joint ventures allowed:** {'Yes' if f['joint_venture_allowed'] else 'No'}")
        for label, key in (("Scope", "scope_items"), ("Other eligibility", "other_eligibility"),
                           ("Documents to submit", "required_documents"),
                           ("Watch out for", "notable_conditions")):
            if f.get(key):
                st.markdown(f"**{label}**\n" + "\n".join(f"- {item}" for item in f[key]))
        st.caption("Read by AI from the downloaded documents. Check the documents before bidding.")


def render_dashboard(df):
    """Metrics, search, tender table, duplicate checks and deletion tools."""
    if not df.empty:
        col1, col2, col3, col4, col5 = st.columns(5)
        col1.metric("Total Scraped", len(df))
        col2.metric("Organizations", df['organisation_chain'].nunique())
        col3.metric("Tender Types", df['tender_type'].nunique())
        if "download_status" in df.columns:
            needs_attention = df["download_status"].fillna("pending").isin(
                ["pending", "downloading", "failed"]
            ).sum()
        else:
            needs_attention = 0
        col4.metric("Downloads to Retry", int(needs_attention))
        try:
            recent_new_count = count_recent_tenders(24)
        except Exception:
            recent_new_count = 0
        col5.metric("New in Last 24h", int(recent_new_count))

        render_saved_searches()

        st.markdown("---")

        has_embeddings = "embedding" in df.columns and df["embedding"].notna().any()
        smart_ready = has_embeddings and semantic.embeddings_available()

        search_col, smart_col = st.columns([4, 1])
        with search_col:
            search_query = st.text_input(
                " Search tenders",
                placeholder="Describe what you supply, e.g. solar street lights, or type a tender ID",
            )
        with smart_col:
            smart = st.toggle(
                "Smart search", value=smart_ready, disabled=not smart_ready,
                help="Matches by meaning, not just exact words. Run 'Categorize & index now' first.",
            )

        f1, f2, f3, f4, f5 = st.columns(5)
        org_list = ["All"] + sorted(df['organisation_chain'].dropna().unique().tolist())
        selected_org = f1.selectbox(" Organization", org_list)
        sector_options = [s for s in sectors.SECTORS if "sector" in df.columns and (df["sector"] == s).any()]
        selected_sectors = f2.multiselect(" Sector", sector_options)
        category_options = ["All"]
        if "tender_category" in df.columns:
            category_options += sorted(c for c in df["tender_category"].dropna().unique() if c != "N/A")
        selected_category = f3.selectbox(" Portal category", category_options)
        closing = f4.selectbox(" Closing", list(CLOSING_WINDOWS))
        emd_band = f5.selectbox(" EMD", list(EMD_BANDS))

        g1, g2, g3 = st.columns([1, 1, 2])
        my_turnover_lakh = g1.number_input(
            " My annual turnover (₹ lakh)", min_value=0.0, value=0.0, step=10.0,
            help="Hide tenders whose documents ask for a higher average turnover. 0 = don't filter.",
        )
        max_months = g2.number_input(
            " Finish within (months)", min_value=0, value=0, step=1,
            help="Hide tenders with a longer completion period. 0 = don't filter.",
        )
        if "facts_status" in df.columns:
            read = int((df["facts_status"] == "done").sum())
            g3.caption(
                f"Turnover and completion come from the tender documents ({read} of {len(df)} read so far). "
                "Tenders whose documents haven't been read are always shown."
            )

        strictness = 0.55
        if smart and search_query:
            strictness = st.slider(
                "Match strictness", 0.40, 0.80, 0.55, 0.01,
                help="Lower shows more loosely related tenders; higher shows only close matches.",
            )

        query_embedding = None
        if smart and search_query.strip():
            try:
                query_embedding = _query_embedding(search_query.strip())
            except Exception as exc:
                st.warning(f"Smart search unavailable, using exact words: {exc}")

        current_filters = {
            "smart": bool(smart), "org": selected_org, "sector_choice": list(selected_sectors),
            "portal_category": selected_category, "closing": closing, "emd_band": emd_band,
            "strictness": float(strictness),
            "my_turnover": my_turnover_lakh * 100_000 or None,
            "max_months": max_months or None,
        }
        filtered_df = filter_tenders(
            df, search_query, query_embedding=query_embedding, **current_filters,
        )
        count_col, save_col = st.columns([4, 1])
        count_col.caption(f"Showing {len(filtered_df)} of {len(df)} tenders.")
        with save_col.popover("Save this search", width="stretch"):
            render_save_search(search_query, current_filters, df)

        display_columns = [c for c in [
            "match_score", "tender_id", "title", "sector", "facts_summary", "organisation_chain",
            "emd_value", "tender_value", "closes_at", "tender_category", "product_category",
            "location", "tender_type", "reference_number",
            "published_date", "first_seen_at", "download_status", "pdf_url"
        ] if c in filtered_df.columns and not (c == "match_score" and query_embedding is None)]

        st.dataframe(
            filtered_df[display_columns],
            width="stretch",
            hide_index=True,
            column_config={
                "match_score": st.column_config.NumberColumn("Match", format="%.2f"),
                "sector": "Sector",
                "facts_summary": st.column_config.TextColumn("Key facts", width="large"),
                "emd_value": st.column_config.NumberColumn("EMD (₹)", format="%,.0f"),
                "closes_at": st.column_config.DatetimeColumn("Closes", format="YYYY-MM-DD HH:mm"),
                "tender_category": "Portal Category",
                "product_category": "Product Category",
                "tender_value": "Tender Value (₹)",
                "location": "Location",
                "tender_id": "Tender ID",
                "reference_number": "Reference No.",
                "published_date": "Published",
                "title": "Title",
                "organisation_chain": "Organization",
                "emd_amount": "EMD Amount",
                "tender_type": "Tender Type",
                "bid_submission_end_date": "Bid Submission End Date",
                "first_seen_at": st.column_config.DatetimeColumn("First Detected", format="YYYY-MM-DD HH:mm"),
                "download_status": st.column_config.TextColumn("Download Status"),
                "pdf_url": st.column_config.LinkColumn("PDFs", display_text=" Open"),
            },
        )

        render_tender_facts(filtered_df)

        if "sector" in df.columns and df["sector"].notna().any():
            with st.expander(" Tenders by sector"):
                counts = df["sector"].fillna("Not yet categorized").value_counts()
                st.bar_chart(counts, horizontal=True)
                if "sector_source" in df.columns:
                    sources = df["sector_source"].map(
                        {"llm": "AI", "similar": "Similar tenders", "rules": "Keywords"}
                    ).fillna("Not yet").value_counts()
                    st.caption("Categorized by: " + ", ".join(f"{k} {v}" for k, v in sources.items()))

        with st.expander(" Recently detected tenders (last 7 days)"):
            if "first_seen_at" in df.columns:
                first_seen = pd.to_datetime(df["first_seen_at"], errors="coerce", utc=True)
                recent_cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=7)
                recent_df = df.loc[first_seen >= recent_cutoff].copy()
                if recent_df.empty:
                    st.info("No newly detected tenders in the last 7 days.")
                else:
                    recent_df["first_seen_at"] = first_seen.loc[recent_df.index]
                    recent_cols = [c for c in [
                        "first_seen_at", "tender_id", "reference_number", "title",
                        "organisation_chain", "download_status"
                    ] if c in recent_df.columns]
                    st.dataframe(recent_df[recent_cols].sort_values("first_seen_at", ascending=False),
                                 width="stretch", hide_index=True)

        with st.expander(" Potential duplicate tenders — review before deleting"):
            possible_duplicates = find_tender_duplicate_candidates(df)
            if possible_duplicates.empty:
                st.success("No likely duplicate tender rows detected.")
            else:
                st.warning("These rows look similar based on normalized ID or reference + organization + title. They are not deleted or merged automatically.")
                st.dataframe(possible_duplicates, width="stretch", hide_index=True)

        with st.expander(" Exact duplicate downloaded archives (SHA-256)"):
            st.caption("Matching SHA-256 hashes mean the archive contents are byte-for-byte identical. Files are retained; nothing is deleted automatically.")
            if st.button("Calculate hashes for existing archives (up to 500)", key="hash_existing_archives"):
                try:
                    with st.spinner("Calculating SHA-256 hashes for existing saved archives..."):
                        hash_result = backfill_missing_document_hashes(500)
                    st.success(
                        f"Hashed {hash_result['hashed']} archive(s). "
                        f"Missing files: {hash_result['missing']}; read errors: {hash_result['failed']}; "
                        f"archives still needing hashes: {hash_result['remaining']}."
                    )
                except Exception as exc:
                    st.error(f"Could not calculate archive hashes: {exc}")
            try:
                duplicate_archives = load_duplicate_document_hashes()
            except Exception as exc:
                duplicate_archives = pd.DataFrame()
                st.warning(f"Could not check archive hashes: {exc}")
            if duplicate_archives.empty:
                st.info("No identical archive hashes are currently recorded. Use the button above to include archives saved before this update.")
            else:
                st.dataframe(duplicate_archives, width="stretch", hide_index=True)

        # --- Manage Tender Data: delete individual, multiple, or all tenders ---
        st.markdown("---")
        st.subheader(" Manage Tender Data")
        st.caption("Deleting a tender also removes its linked document records and locally saved tender folder.")

        tender_options = {
            f"{row['tender_id']} — {str(row.get('title') or 'Untitled tender')[:90]}": str(row['tender_id'])
            for _, row in df.iterrows()
        }
        option_labels = list(tender_options.keys())

        delete_tab_one, delete_tab_many, delete_tab_all = st.tabs([
            "Delete individual", "Delete multiple", "Delete all"
        ])

        with delete_tab_one:
            one_label = st.selectbox(
                "Choose a tender to delete", option_labels, key="delete_one_tender"
            )
            st.warning("This permanently deletes the selected tender and its locally saved files.")
            if st.button("Delete this tender", type="primary", key="delete_one_button"):
                try:
                    removed = delete_tender_records([tender_options[one_label]])
                    st.success(f"Deleted {removed} tender entry/entries and associated local data.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Could not delete tender: {e}")

        with delete_tab_many:
            many_labels = st.multiselect(
                "Choose one or more tenders", option_labels, key="delete_many_tenders"
            )
            st.caption(f"Selected: {len(many_labels)} tender(s)")
            if st.button(
                "Delete selected tenders", type="primary", key="delete_many_button",
                disabled=not many_labels,
            ):
                try:
                    selected_ids = [tender_options[label] for label in many_labels]
                    removed = delete_tender_records(selected_ids)
                    st.success(f"Deleted {removed} tender entry/entries and associated local data.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Could not delete selected tenders: {e}")

        with delete_tab_all:
            st.warning("This permanently deletes ALL tender entries, document records, and tender folders under tender_downloads.")
            confirm_all = st.checkbox(
                "I understand this will delete all tender data", key="confirm_delete_all_tenders"
            )
            if st.button(
                "Delete ALL tender data", type="primary", key="delete_all_tenders_button",
                disabled=not confirm_all,
            ):
                try:
                    removed = delete_tender_records(None)
                    st.success(f"Deleted all tender data ({removed} tender entries).")
                    st.rerun()
                except Exception as e:
                    st.error(f"Could not delete all tender data: {e}")
    else:
        st.info("The database is currently empty. Click ' Start' in the sidebar to begin building your database.")


def schedule_refresh(controller):
    """While the scraper runs, refresh the page so the console + table stay live
    and the Stop button remains responsive."""
    if controller.is_running():
        time.sleep(2)
        st.rerun()
    elif controller.auto_enabled:
        time.sleep(10)
        st.rerun()


def main():
    """Render the whole app. Called on every Streamlit rerun from app.py."""
    auto_removed = run_startup_tasks()
    controller = get_controller()

    st.title(" CPPP Data Command Center")
    render_sidebar(controller, auto_removed)

    # --- Dashboard ------------------------------------------------------------- #
    render_dashboard(load_tenders())

    schedule_refresh(controller)
