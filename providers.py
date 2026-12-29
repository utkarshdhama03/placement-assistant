"""Send a notice to a model: Groq over the internet, or Ollama on this laptop.

Both return the model's raw answer. Checking it is extraction.py's job.
"""

import json
import math
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ENV_FILE = Path(__file__).parent / ".env"
ANSWER_TOKENS = 2048

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_TIMEOUT = 60

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
OLLAMA_MODEL = "qwen3:8b"
OLLAMA_TIMEOUT = 300  # the first call also loads the model, which is slow
OLLAMA_CONTEXT = 8192


class ExtractionError(Exception):
    """Extraction failed. The message is written for me to read."""


class Unavailable(ExtractionError):
    """The provider could not be used at all, so this says nothing about the model."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after  # seconds, when the provider says


@dataclass(frozen=True)
class Settings:
    provider: str = "groq"
    groq_api_key: str = field(default="", repr=False)  # never shown when printed
    groq_model: str = "qwen/qwen3.8-27b"

    @property
    def label(self) -> str:
        """The provider and model, such as "groq qwen/qwen3.8-27b"."""
        model = self.groq_model if self.provider == "groq" else OLLAMA_MODEL
        return f"{self.provider} {model}"


def load_settings() -> Settings:
    """Read .env each time, so a change works without restarting the app."""
    values = dotenv_values(ENV_FILE, encoding="utf-8-sig")
    return Settings(
        provider=(values.get("EXTRACTION_PROVIDER") or Settings.provider).lower(),
        groq_api_key=(values.get("GROQ_API_KEY") or "").strip(),
        groq_model=values.get("GROQ_MODEL") or Settings.groq_model,
    )


def ask_model(
    instructions: str, notice: str, schema: dict, settings: Settings | None = None
) -> str:
    """Ask the chosen provider and return its raw answer."""
    settings = settings or load_settings()
    if settings.provider == "groq":
        return _ask_groq(instructions, notice, schema, settings)
    if settings.provider == "ollama":
        return _ask_ollama(instructions, notice, schema)
    raise Unavailable("EXTRACTION_PROVIDER in .env must be groq or ollama.")


def _messages(instructions: str, notice: str) -> list[dict]:
    return [
        {"role": "system", "content": instructions},
        {"role": "user", "content": notice},
    ]


def _request(url: str, body: dict, key: str = "") -> urllib.request.Request:
    request = urllib.request.Request(
        url,
        json.dumps(body).encode(),
        # Groq blocks Python's default User-Agent.
        {"Content-Type": "application/json", "User-Agent": "python-client/1.0"},
    )
    if key:
        # "Unredirected" means the key is not passed on if Groq sends us elsewhere.
        request.add_unredirected_header("Authorization", f"Bearer {key}")
    return request


def _send(request, timeout: float, name: str, unreachable: str) -> dict:
    """Send a request and return the reply. HTTP errors are left to the caller."""
    slow = f"{name} took too long to answer."
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError:
        raise
    except TimeoutError:
        raise ExtractionError(slow) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise ExtractionError(slow) from None
        raise Unavailable(unreachable) from None
    except (OSError, ValueError):
        raise ExtractionError(f"{name} sent an answer that could not be read.") from None


# Groq


def _ask_groq(instructions: str, notice: str, schema: dict, settings: Settings) -> str:
    key = settings.groq_api_key
    if not key:
        raise Unavailable("There is no Groq key yet. Add GROQ_API_KEY to the .env file.")
    if not re.fullmatch(r"[!-~]+", key):
        raise Unavailable("GROQ_API_KEY in .env has spaces or unusual characters in it.")
    body = {
        "model": settings.groq_model,
        "temperature": 0,
        "max_completion_tokens": ANSWER_TOKENS,
        "messages": _messages(instructions, notice),
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "notice", "strict": True, "schema": schema},
        },
    }
    if settings.groq_model.startswith("qwen/"):
        body |= {"reasoning_effort": "none", "reasoning_format": "hidden"}
    elif settings.groq_model.startswith("openai/gpt-oss"):
        # These models cannot turn thinking off.
        body |= {"reasoning_effort": "low", "include_reasoning": False}
    try:
        reply = _send(
            _request(GROQ_URL, body, key),
            GROQ_TIMEOUT,
            "Groq",
            "Groq could not be reached. Check your internet connection.",
        )
    except urllib.error.HTTPError as error:
        error.close()
        raise _groq_error(error, settings.groq_model) from None
    try:
        choice = reply["choices"][0]
        answer = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        answer = None
    if not isinstance(answer, str):
        raise ExtractionError("Groq sent an answer that could not be read.")
    if choice.get("finish_reason") == "length":
        raise ExtractionError("The model's answer was cut off before the end.")
    return answer


def _groq_error(error: urllib.error.HTTPError, model: str) -> ExtractionError:
    """Turn an HTTP error into a message. Groq's own text is never repeated."""
    code = error.code
    if code == 401:
        return Unavailable("Groq did not accept the key. Check GROQ_API_KEY in .env.")
    if code == 403:
        return Unavailable(
            "Groq refused the request (403). Your key may not allow this model, or "
            "your network or VPN may be blocked."
        )
    if code == 404:
        return Unavailable(f"Groq does not offer {model}. Check GROQ_MODEL in .env.")
    if code == 413:
        return ExtractionError("This notice is too long for your Groq limit.")
    if code == 429:
        return _rate_limited(error.headers.get("retry-after"))
    if code >= 500:
        return Unavailable(f"Groq is having problems ({code}). Try again later.")
    return ExtractionError(f"Groq could not process this notice (error {code}).")


def _rate_limited(header: str | None) -> Unavailable:
    try:
        seconds = float(header)
    except (TypeError, ValueError):
        return Unavailable("You have reached Groq's free limit. Try again later.")
    if seconds < 120:
        wait = f"{math.ceil(seconds)} seconds"
    else:
        wait = f"{math.ceil(seconds / 60)} minutes"
    return Unavailable(f"You have reached Groq's free limit. Try again in {wait}.", seconds)


# Ollama


def _ask_ollama(instructions: str, notice: str, schema: dict) -> str:
    body = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "think": False,
        "format": schema,
        "keep_alive": "10m",
        "options": {
            "temperature": 0,
            "num_ctx": OLLAMA_CONTEXT,
            "num_predict": ANSWER_TOKENS,
        },
        "messages": _messages(instructions, notice),
    }
    try:
        reply = _send(
            _request(OLLAMA_URL, body),
            OLLAMA_TIMEOUT,
            "Ollama",
            "Ollama is not running. Start it and try again.",
        )
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            raise Unavailable(
                f"Ollama does not have {OLLAMA_MODEL}. Run: ollama pull {OLLAMA_MODEL}"
            ) from None
        raise ExtractionError(f"Ollama reported an error ({error.code}).") from None
    try:
        answer = reply["message"]["content"]
    except (KeyError, TypeError):
        raise ExtractionError("Ollama sent an answer that could not be read.") from None
    if reply.get("done_reason") == "length":
        raise ExtractionError("The model's answer was cut off before the end.")
    if reply.get("prompt_eval_count", 0) > OLLAMA_CONTEXT - ANSWER_TOKENS:
        raise ExtractionError("This notice is too long for the model.")
    return answer
