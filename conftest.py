import pytest

import gmail
import providers
import sources


def no_network(*args, **kwargs):
    raise AssertionError("A test tried to reach a real job source.")


@pytest.fixture(autouse=True)
def stay_offline(monkeypatch, tmp_path):
    """No test may read my real .env file or reach a real model."""
    monkeypatch.setattr(providers, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(providers, "GROQ_URL", "http://127.0.0.1:1/")
    monkeypatch.setattr(providers, "OLLAMA_URL", "http://127.0.0.1:1/")
    monkeypatch.setattr(sources, "fetch_json", no_network)
    monkeypatch.setattr(gmail, "call_google", no_network)
    monkeypatch.setattr(gmail, "HERE", tmp_path)  # never my real sign-in files
    for name in ("EXTRACTION_PROVIDER", "GROQ_API_KEY", "GROQ_MODEL"):
        monkeypatch.delenv(name, raising=False)
