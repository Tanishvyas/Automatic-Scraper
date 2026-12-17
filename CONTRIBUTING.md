# Contributing

How changes are made to this project. It applies to the owner as much as to anyone else.

## Workflow

1. **Start from an issue.** Every piece of work has a GitHub issue that says what and why, with acceptance criteria. Issues are grouped into milestones (see the Issues tab).
2. **Branch from `main`.** Name it after the change, for example `feature/saved-search-export` or `fix/captcha-case`.
3. **Commit in small steps** with messages in the imperative ("Add turnover filter", not "added stuff").
4. **Open a pull request** that links the issue (`Closes #12`), explains the change and how it was tested, and has screenshots for UI changes.
5. **Wait for CI.** The tests, frontend build and Docker build must all pass.
6. **Review and merge** with "Squash and merge", so `main` has one commit per change. Delete the branch.
7. **Update `CHANGELOG.md`** under Unreleased in the same pull request.

`main` is always runnable. Never push to it directly.

## Definition of done

A change is done when:

- [ ] It does what the issue asked, and the acceptance criteria are met.
- [ ] New logic has tests; bug fixes have a test that failed before the fix.
- [ ] `pytest` passes locally and CI is green.
- [ ] For changes to `scraper.py`, `portal.py` or `captcha.py`: the manual checklist in [docs/testing.md](docs/testing.md#5-manual-acceptance-checklist) was run against the live portal.
- [ ] For changes to `captcha.py`, `search.py` or `semantic.py`: the evaluation scripts were rerun and the results added to the log in docs/testing.md.
- [ ] Docs are updated: README for anything a user sees, `docs/architecture.md` for structural changes, a new ADR for a significant design decision, `docs/requirements.md` if a requirement changed.
- [ ] No secrets, downloaded tenders or model files are committed.
- [ ] If the frontend changed, `npm run build` was run and `tender_scraper/web/` is committed.

## Code style

- Python: PEP 8, 4 spaces, functions small enough to test. Keep portal page details in `portal.py` and keep web framework code in `api.py` only.
- TypeScript: strict mode is on; fix type errors rather than silencing them.
- Settings come from environment variables via `config.py`; add new ones to `.env.example` with a comment.

## Versions

Releases follow semantic versioning: a new major version for changes that need users to do something (a new database requirement, a changed run command), minor for new features, patch for fixes. Tag a release on `main` (`git tag v1.4.0 && git push --tags`) and move the Unreleased notes in the changelog under that version.
