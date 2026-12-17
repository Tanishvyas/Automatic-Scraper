# 0002. Replace Streamlit with a FastAPI backend and React frontend

- Status: Accepted
- Date: 2026-12-14
- Pull requests: #5, #6

## Context

The dashboard was written in Streamlit. Streamlit reruns the whole script on every click, which made the tender table slow once there were thousands of rows, made a live scan log awkward (polling by rerunning everything), and limited the layout: no drawer for tender details, no proper tabs, little control over styling. The business logic also imported Streamlit (`st.cache_resource`) in places, mixing UI and logic.

## Decision

- Backend: FastAPI (`tender_scraper/api.py`) exposes the existing modules as a JSON API under `/api`, with request models validated by Pydantic and automatic OpenAPI docs at `/api/docs`.
- Frontend: React with TypeScript, built by Vite (`frontend/`), using TanStack Query for fetching and polling.
- The built frontend is committed into `tender_scraper/web/` and served by FastAPI, so running the app still needs only Python.
- Streamlit imports were removed from all logic modules.

## Options considered

1. Keep Streamlit and optimise. Rejected: the rerun model is the root cause.
2. Server-rendered pages (Flask + Jinja + htmx). Simpler build, but the live log, drawer and filters would need much custom JavaScript anyway.
3. FastAPI + React (chosen): clear separation of API and UI, typed on both sides, and the API can be used by other clients or scripts.

## Consequences

- Clean layering: UI, API, services, data ([architecture](../architecture.md)).
- Contributors who change the UI need Node.js; users do not.
- Committing built files means a UI change must include a rebuild; the CI `frontend` job checks that the source still type-checks and builds.
