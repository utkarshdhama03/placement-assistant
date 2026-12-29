"""Tests for talking to Groq and Ollama, using a small fake server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import providers
from providers import ExtractionError, Settings, Unavailable, ask_model, load_settings

KEY = "gsk_test_secret"
GROQ = Settings(provider="groq", groq_api_key=KEY)
OLLAMA = Settings(provider="ollama")
GROQ_OK = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
OLLAMA_OK = {"message": {"content": "{}"}, "done_reason": "stop"}


@pytest.fixture
def server(monkeypatch):
    """Start a server that gives one prepared reply. Return a function to set it."""
    reply = {}
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            reply["request"] = json.loads(self.rfile.read(size))
            reply["sent_headers"] = self.headers
            if reply.get("hang"):
                release.wait(5)
            self.send_response(reply["status"])
            for name, value in reply["headers"].items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(reply["body"])

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    for name in ("GROQ_URL", "OLLAMA_URL"):
        monkeypatch.setattr(providers, name, f"http://127.0.0.1:{server.server_port}/")

    def prepare(body, status=200, hang=False, headers=None):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        reply.update(body=body, status=status, hang=hang, headers=headers or {})
        return reply

    yield prepare
    release.set()
    server.shutdown()
    server.server_close()


def ask(settings):
    return ask_model("rules", "notice", {"type": "object"}, settings)


# Settings


def test_groq_and_qwen_are_the_defaults():
    settings = load_settings()
    assert (settings.provider, settings.groq_model) == ("groq", "qwen/qwen3.8-27b")
    assert settings.groq_api_key == ""


def test_settings_come_from_the_env_file():
    providers.ENV_FILE.write_text(
        f"EXTRACTION_PROVIDER = Ollama\nGROQ_API_KEY='{KEY}'\n"
        "GROQ_MODEL=openai/gpt-oss-120b\n",
        encoding="utf-8-sig",  # what Notepad may write
    )
    assert load_settings() == Settings("ollama", KEY, "openai/gpt-oss-120b")


def test_key_is_not_shown_when_settings_are_printed():
    assert KEY not in repr(GROQ) and KEY not in str(GROQ)


def test_unknown_provider():
    with pytest.raises(Unavailable, match="EXTRACTION_PROVIDER"):
        ask(Settings(provider="other"))


# Groq


def test_groq_request(server):
    reply = server(GROQ_OK)
    assert ask(GROQ) == "{}"
    request = reply["request"]
    assert request["model"] == "qwen/qwen3.8-27b"
    assert request["temperature"] == 0
    assert request["reasoning_effort"] == "none"
    assert request["response_format"]["type"] == "json_schema"
    assert request["response_format"]["json_schema"]["strict"] is True
    assert request["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert reply["sent_headers"]["Authorization"] == f"Bearer {KEY}"
    # Groq blocks Python's default User-Agent.
    assert "urllib" not in reply["sent_headers"]["User-Agent"].lower()


def test_gpt_oss_cannot_turn_thinking_off_so_it_uses_the_lowest(server):
    reply = server(GROQ_OK)
    ask(Settings("groq", KEY, "openai/gpt-oss-120b"))
    assert reply["request"]["reasoning_effort"] == "low"
    assert "reasoning_format" not in reply["request"]


@pytest.mark.parametrize("key", ["", "two words", "clé", "line\nbreak"])
def test_missing_or_malformed_key_is_never_sent_or_shown(server, key):
    reply = server(GROQ_OK)
    with pytest.raises(Unavailable, match="GROQ_API_KEY") as error:
        ask(Settings("groq", key))
    assert "request" not in reply
    assert not key or key not in str(error.value)


@pytest.mark.parametrize(
    "status, kind, message",
    [
        (401, Unavailable, "did not accept the key"),
        (403, Unavailable, "refused"),
        (404, Unavailable, "GROQ_MODEL"),
        (413, ExtractionError, "too long"),
        (400, ExtractionError, "400"),
        (503, Unavailable, "having problems"),
    ],
)
def test_groq_errors(server, status, kind, message):
    server({"error": {"message": f"echo {KEY}"}}, status)
    with pytest.raises(ExtractionError, match=message) as error:
        ask(GROQ)
    assert type(error.value) is kind
    assert KEY not in str(error.value)


@pytest.mark.parametrize(
    "wait, message", [("7.2", "8 seconds"), ("600", "10 minutes"), (None, "later")]
)
def test_groq_rate_limit_says_how_long_to_wait(server, wait, message):
    server({}, 429, headers={"retry-after": wait} if wait else {})
    with pytest.raises(Unavailable, match=message) as error:
        ask(GROQ)
    assert error.value.retry_after == (float(wait) if wait else None)


def test_no_internet():
    with pytest.raises(Unavailable, match="internet"):
        ask(GROQ)


@pytest.mark.parametrize(
    "body, message",
    [
        (b"not json", "could not be read"),
        ({"choices": []}, "could not be read"),
        ({"choices": [{"message": {"content": None}}]}, "could not be read"),
        (
            {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]},
            "cut off",
        ),
    ],
)
def test_groq_bad_replies(server, body, message):
    server(body)
    with pytest.raises(ExtractionError, match=message):
        ask(GROQ)


def test_key_is_not_passed_on_when_redirected(server):
    reply = server({}, 302, headers={"Location": "http://127.0.0.1:1/elsewhere"})
    request = providers._request("http://127.0.0.1/", {}, KEY)
    assert "Authorization" in request.unredirected_hdrs
    assert "Authorization" not in request.headers
    with pytest.raises(ExtractionError):
        ask(GROQ)
    assert reply["request"]


# Ollama


def test_ollama_request(server):
    reply = server(OLLAMA_OK)
    assert ask(OLLAMA) == "{}"
    request = reply["request"]
    assert request["think"] is False
    assert request["format"] == {"type": "object"}
    assert request["options"]["temperature"] == 0
    assert reply["sent_headers"]["Authorization"] is None


@pytest.mark.parametrize(
    "body, status, message",
    [
        ({"error": "model not found"}, 404, "ollama pull"),
        ({"error": "broken"}, 500, "error"),
        (b"not json", 200, "could not be read"),
        ({}, 200, "could not be read"),
        ({"message": {"content": "{"}, "done_reason": "length"}, 200, "cut off"),
        (OLLAMA_OK | {"prompt_eval_count": 9999}, 200, "too long"),
    ],
)
def test_ollama_problems(server, body, status, message):
    server(body, status)
    with pytest.raises(ExtractionError, match=message):
        ask(OLLAMA)


def test_ollama_not_running():
    with pytest.raises(Unavailable, match="not running"):
        ask(OLLAMA)


@pytest.mark.parametrize("settings", [GROQ, OLLAMA], ids=["groq", "ollama"])
def test_slow_model(server, monkeypatch, settings):
    monkeypatch.setattr(providers, "GROQ_TIMEOUT", 0.1)
    monkeypatch.setattr(providers, "OLLAMA_TIMEOUT", 0.1)
    server({}, hang=True)
    with pytest.raises(ExtractionError, match="too long to answer"):
        ask(settings)
