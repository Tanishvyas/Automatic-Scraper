"""Provider choice and request shape for llm.py (Gemini, Groq, Claude).

A local HTTP server stands in for the Gemini and Groq APIs, so the real
SDKs build and send their requests and parse the answers.
"""
import http.server
import json
import threading
from typing import List, Optional

import pytest
from pydantic import BaseModel

from tender_scraper import llm


class Item(BaseModel):
    name: str
    months: Optional[float]


class Answer(BaseModel):
    items: List[Item]


ANSWER = {"items": [{"name": "road", "months": 6}]}


@pytest.fixture()
def clean_env(monkeypatch):
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY",
                "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "LLM_PROVIDERS", "TENDER_AI_DISABLE_LLM",
                "GEMINI_MODEL", "GROQ_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(llm.os.path, "isdir", lambda p: False)
    # Provider choice is about keys and order, so act as if every SDK is
    # installed. The request tests below skip when their SDK is missing.
    monkeypatch.setattr(llm, "_installed", lambda provider: True)


def test_provider_order(clean_env, monkeypatch):
    assert llm.providers("facts") == []
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "m")
    assert llm.providers("facts") == ["gemini", "groq"]
    assert llm.providers("sectors") == ["groq", "gemini"]
    assert llm.describe("facts") == "Gemini, then Groq"
    monkeypatch.setenv("LLM_PROVIDERS", "groq")
    assert llm.providers("facts") == ["groq"]


def test_strict_schema_requires_everything():
    schema = llm.strict_schema(Answer.model_json_schema())
    item = schema["$defs"]["Item"]
    assert item["required"] == ["name", "months"] and item["additionalProperties"] is False
    assert schema["required"] == ["items"] and schema["additionalProperties"] is False


def test_falls_back_to_next_provider(clean_env, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GEMINI_API_KEY", "m")
    calls = []

    def broken(*a):
        calls.append("gemini")
        raise RuntimeError("quota")

    def works(system, prompt, model, max_tokens):
        calls.append(("groq", prompt))
        return model.model_validate(ANSWER), "stub"

    monkeypatch.setitem(llm._ASK, "gemini", broken)
    monkeypatch.setitem(llm._ASK, "groq", works)
    parsed, name = llm.structured("sys", "long text", Answer, task="facts", fit=lambda p: p + ":short")
    assert parsed.items[0].name == "road" and name == "stub"
    assert calls == ["gemini", ("groq", "groq:short")]

    monkeypatch.setitem(llm._ASK, "groq", broken)
    with pytest.raises(RuntimeError, match="gemini: quota"):
        llm.structured("sys", "x", Answer, task="sectors")


@pytest.fixture()
def stub_api():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), body))
            if "generateContent" in self.path:
                reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(ANSWER)}]},
                                         "finishReason": "STOP"}]}
            else:
                reply = {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": json.dumps(ANSWER)}}]}
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()


def test_gemini_request(clean_env, monkeypatch, stub_api):
    pytest.importorskip("google.genai")
    from google import genai

    url, seen = stub_api
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    original = genai.Client
    monkeypatch.setattr(genai, "Client", lambda **kw: original(http_options={"base_url": url}, **kw))
    parsed, model = llm._ask_gemini("be brief", "the documents", Answer, 1000)
    assert parsed == Answer.model_validate(ANSWER) and model == "gemini-3.8-flash"
    path, headers, body = seen[0]
    assert "models/gemini-3.8-flash:generateContent" in path
    assert headers.get("x-goog-api-key") == "test-key"
    assert body["systemInstruction"]["parts"][0]["text"] == "be brief"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"]["required"] == ["items"]


def test_groq_request(clean_env, monkeypatch, stub_api):
    pytest.importorskip("groq")
    url, seen = stub_api
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_BASE_URL", url)
    parsed, model = llm._ask_groq("be brief", "titles", Answer, 1000)
    assert parsed == Answer.model_validate(ANSWER) and model == "openai/gpt-oss-120b"
    path, headers, body = seen[0]
    assert path.endswith("/chat/completions") and headers["Authorization"] == "Bearer test-key"
    assert body["messages"][0] == {"role": "system", "content": "be brief"}
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"]["additionalProperties"] is False
