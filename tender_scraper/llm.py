"""One way to ask an AI model for structured (JSON) answers.

Sectors (sectors.py) and document facts (facts.py) both need "read this,
answer in this shape". This module sends that request to whichever
provider has a key in .env, trying the next one if a call fails:

- Gemini: GEMINI_API_KEY (or GOOGLE_API_KEY), model GEMINI_MODEL
- Groq:   GROQ_API_KEY, model GROQ_MODEL
- Claude: ANTHROPIC_API_KEY or `ant auth login`, model TENDER_LLM_MODEL

LLM_PROVIDERS (e.g. "gemini,groq") sets the order and which ones to use.
Without it, document facts try Gemini first (long documents fit its large
context) and sectors try Groq first (short, fast requests).
"""

import json
import os

DEFAULT_MODELS = {
    "gemini": "gemini-3.8-flash",
    "groq": "openai/gpt-oss-120b",
    "claude": "claude-opus-5-5",
}
MODEL_ENV = {"gemini": "GEMINI_MODEL", "groq": "GROQ_MODEL", "claude": "TENDER_LLM_MODEL"}
# Default order per task when LLM_PROVIDERS is not set.
TASK_ORDER = {
    "facts": ("gemini", "groq", "claude"),
    "sectors": ("groq", "gemini", "claude"),
}
# Groq's free tier allows few tokens per minute, so send it less document text.
MAX_INPUT_CHARS = {"groq": int(os.getenv("GROQ_MAX_CHARS", "24000"))}


def _has_key(provider):
    if provider == "gemini":
        return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    if provider == "groq":
        return bool(os.getenv("GROQ_API_KEY"))
    if provider == "claude":
        return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
                    or os.getenv("ANTHROPIC_PROFILE")
                    or os.path.isdir(os.path.expanduser("~/.config/anthropic")))
    return False


def _installed(provider):
    module = {"gemini": "google.genai", "groq": "groq", "claude": "anthropic"}[provider]
    try:
        __import__(module)
        return True
    except ImportError:
        return False


def providers(task="sectors"):
    """Providers to try for ``task``, in order, that have a key and an SDK."""
    if os.getenv("TENDER_AI_DISABLE_LLM"):
        return []
    chosen = os.getenv("LLM_PROVIDERS")
    order = ([p.strip().lower() for p in chosen.split(",") if p.strip()] if chosen
             else list(TASK_ORDER.get(task, TASK_ORDER["sectors"])))
    return [p for p in order if p in DEFAULT_MODELS and _has_key(p) and _installed(p)]


def available(task="sectors"):
    return bool(providers(task))


def describe(task="sectors"):
    """Short label for the dashboard, e.g. 'Gemini, then Groq'."""
    names = {"gemini": "Gemini", "groq": "Groq", "claude": "Claude"}
    found = [names[p] for p in providers(task)]
    return ", then ".join(found)


def model_for(provider):
    return os.getenv(MODEL_ENV[provider]) or DEFAULT_MODELS[provider]


def strict_schema(schema):
    """Make a Pydantic JSON schema acceptable to strict structured outputs:
    every object lists all its properties as required and allows no others."""
    if isinstance(schema, dict):
        out = {k: strict_schema(v) for k, v in schema.items()}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        for drop in ("default", "title"):
            if drop in out and not isinstance(out[drop], dict):
                out.pop(drop)
        return out
    if isinstance(schema, list):
        return [strict_schema(v) for v in schema]
    return schema


def _ask_gemini(system, prompt, schema_model, max_tokens):
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    model = model_for("gemini")
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema_model.model_json_schema(),
            max_output_tokens=max_tokens,
        ),
    )
    text = response.text or ""
    if not text.strip():
        raise RuntimeError("Gemini returned an empty answer.")
    return schema_model.model_validate_json(text), model


def _ask_groq(system, prompt, schema_model, max_tokens):
    from groq import Groq

    client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    model = model_for("groq")
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": schema_model.__name__,
                "strict": True,
                "schema": strict_schema(schema_model.model_json_schema()),
            },
        },
        max_completion_tokens=max_tokens,
    )
    return schema_model.model_validate(json.loads(response.choices[0].message.content or "{}")), model


def _ask_claude(system, prompt, schema_model, max_tokens):
    import anthropic

    model = model_for("claude")
    extra = {}
    if "haiku" not in model:
        # Retry on another model if this one declines; Haiku has no server-side fallback.
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    response = anthropic.Anthropic().beta.messages.parse(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": prompt}],
        output_format=schema_model,
        **extra,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise RuntimeError(f"Claude did not answer (stop reason: {response.stop_reason}).")
    return response.parsed_output, getattr(response, "model", model)


_ASK = {"gemini": _ask_gemini, "groq": _ask_groq, "claude": _ask_claude}


def structured(system, prompt, schema_model, task="sectors", max_tokens=8000, fit=None):
    """Ask the configured providers in turn; return (parsed model, model name).

    ``fit(provider)`` may return a shorter prompt for providers with tight
    limits. Raises the last error if every provider fails.
    """
    order = providers(task)
    if not order:
        raise RuntimeError("No AI provider is set up (add GEMINI_API_KEY or GROQ_API_KEY to .env).")
    last = None
    for provider in order:
        text = fit(provider) if fit else prompt
        try:
            return _ASK[provider](system, text, schema_model, max_tokens)
        except Exception as exc:  # Try the next provider.
            last = RuntimeError(f"{provider}: {exc}")
    raise last
