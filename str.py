"""Entry point: ``streamlit run str.py``.

The app itself lives in the ``tender_scraper`` package. Streamlit reruns this
file on every interaction, and each rerun renders the page through ``main()``.
"""

import streamlit as st

from tender_scraper.ui import main

st.set_page_config(page_title="Tender Scraper & Dashboard", layout="wide")

main()
