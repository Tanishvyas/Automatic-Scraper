# Changelog

All notable changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/). Every change reaches `main` through a pull request; the number is in brackets.

## [Unreleased]

### Added
- Software requirements specification, architecture document with diagrams, five architecture decision records, testing and evaluation guide, contributing guide and this changelog (`docs/`).
- GitHub Actions CI: full test suite against PostgreSQL 16 with coverage, frontend type check and build, Docker image build.
- `Dockerfile` and `docker-compose.yml` to run the app and PostgreSQL with one command.
- `scripts/evaluate_captcha.py` and `scripts/label_captchas.py` to measure CAPTCHA accuracy on real saved samples.
- `scripts/evaluate_search.py` to score keyword and smart search with precision@k, recall@k, MRR and nDCG.
- Tests for the web API, duplicate detection, expiry, scan settings and the evaluation measures.

### Changed
- `requirements.txt` pins exact versions; pytest moved to `requirements-dev.txt`.
- The file server's listen address, host name and port, and the download folder, can be set from the environment (needed in Docker).
- The API uses FastAPI's lifespan handler instead of the deprecated startup event.

### Removed
- The optional third AI provider; sector labels and document facts use Gemini and Groq.

### Fixed
- The LLM provider tests no longer fail when the Gemini or Groq SDK is not installed.
- Out-of-date mentions of a single AI provider in the README, `.env.example` and `sectors.py`.

## [1.3.0] - 2026-12-15
### Changed
- The CAPTCHA solver always reads exactly 6 characters, with its own decoding of ddddocr's output and letter-case recovery from glyph shapes. Answered CAPTCHAs can be saved for measurement. [#7]

## [1.2.0] - 2026-12-14
### Added
- FastAPI backend and React + TypeScript dashboard, replacing Streamlit. [#5]
- Beige and dark themes, segmented tabs and a top band layout. [#6]
- Key facts read from tender documents by AI (turnover, experience, completion period, eligibility), with turnover and duration filters. [#4]
- Saved searches that flag new matches after every scan, with optional email alerts. [#4]
- Gemini and Groq as AI providers, with fallback between them. [#4]

## [1.1.0] - 2026-12-14
### Added
- Scraper for the redesigned (Dec 2026) etenders and eprocure Advanced Search. [#2]
- Sector categories from AI, similar tenders or keyword rules; smart search with local embeddings; EMD, closing-date and sector filters. [#2]
- `.rar` and `.7z` archives inside tender bundles are unpacked and open as folders. [#3]

## [1.0.0] - 2026-12-13
### Changed
- Split the single `str.py` script into the `tender_scraper` package; entry point renamed to `app.py`. Behaviour unchanged. [#1]

## [0.1.0] - 2026-12-13
- First version under git: Streamlit dashboard, Playwright scraper, PostgreSQL storage, download verification and retries, duplicate detection. Developed before this repository existed.

[#1]: https://github.com/Tanishvyas/automatic-scraper/pull/1
[#2]: https://github.com/Tanishvyas/automatic-scraper/pull/2
[#3]: https://github.com/Tanishvyas/automatic-scraper/pull/3
[#4]: https://github.com/Tanishvyas/automatic-scraper/pull/4
[#5]: https://github.com/Tanishvyas/automatic-scraper/pull/5
[#6]: https://github.com/Tanishvyas/automatic-scraper/pull/6
[#7]: https://github.com/Tanishvyas/automatic-scraper/pull/7
