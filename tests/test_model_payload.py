"""Tests for the Ollama request-payload builder.

These run without any network: build_ollama_payload is pure, so we can assert
the exact JSON a real model would receive — including the `think` toggle.
"""
from services.core.config import Settings
from services.core.model_backend import build_ollama_payload


def _payload(think=None, history=None):
    settings = Settings(
        _env_file=None,
        model_backend="ollama",
        ollama_model="qwen3:8b",
        ollama_think=think,
    )
    return build_ollama_payload(settings, "you are jarvis", history or [], "hello")


def test_payload_basics():
    p = _payload()
    assert p["model"] == "qwen3:8b"
    assert p["stream"] is False
    # system prompt first, user message last
    assert p["messages"][0] == {"role": "system", "content": "you are jarvis"}
    assert p["messages"][-1] == {"role": "user", "content": "hello"}


def test_payload_includes_history_in_order():
    p = _payload(history=[("user", "one"), ("assistant", "two")])
    roles = [m["role"] for m in p["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_payload_omits_think_when_unset():
    assert "think" not in _payload(think=None)


def test_payload_forces_think_when_configured():
    assert _payload(think=False)["think"] is False
    assert _payload(think=True)["think"] is True
