# 0004. Support several AI providers behind one adapter, with local fallbacks

- Status: Accepted
- Date: 2026-12-14
- Pull requests: #2, #4

## Context

Two features need a language model: picking a sector for each tender from its title, and reading eligibility facts out of long tender documents. The user wanted free tiers (Gemini and Groq) rather than one paid provider. Free tiers have tight rate and token limits, so any single provider will sometimes fail.

## Decision

- `llm.py` offers one function, `structured(system, prompt, schema, task)`, that returns a validated Pydantic object. Provider-specific code (Gemini, Groq, Claude) sits behind it.
- Providers are tried in a per-task order: documents go to Gemini first (large context), titles to Groq first (fast). `LLM_PROVIDERS` overrides the order. A failure moves on to the next provider.
- Every request asks for JSON that must match a strict schema, so answers are machine-checked.
- Sectors never depend on AI alone: without a key, a tender copies the sector of its most similar AI-labelled neighbours, then falls back to keyword rules.
- Each tender is sent to the AI once per task, and facts are capped per scan (`TENDER_FACTS_PER_RUN`).

## Consequences

- The app works fully with no AI key (NFR-8); AI improves quality when present.
- Adding a provider means one new `_ask_x` function; callers do not change.
- Tests use a local HTTP stub for the provider APIs, so request formats are checked without network or keys.
