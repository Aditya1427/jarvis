"""Model adapter layer — the seam that keeps Jarvis modular.

Teaching notes
--------------
* The rest of the app never talks to a model directly; it calls
  ``generate_reply(settings, ...)``. Swapping mock -> Ollama -> llama.cpp ->
  a bigger machine later is a config change, not a rewrite. This is the
  blueprint's "Model adapter" backlog item.
* Two backends in v0.1:
    - ``mock``:   deterministic echo. The API, DB, logging and policy layers
                  are all real; only the "brain" is fake. Great for tests and
                  for running on the 3.2 GB Dell while inference lives elsewhere.
    - ``ollama``: POST {base_url}/api/chat with stream=false.
* Every failure mode (unreachable, timeout, bad status, weird payload) is
  converted into ``ModelBackendError`` with an actionable message — the
  blueprint requires logging "failure reason", and the API turns this into
  a clean HTTP 502 instead of a stack trace.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from .config import Settings


class ModelBackendError(RuntimeError):
    """The model backend failed; carries a human-readable, actionable reason."""


@dataclass(frozen=True)
class ModelReply:
    text: str
    model: str
    backend: str
    latency_ms: int


async def generate_reply(
    settings: Settings,
    system_prompt: str,
    history: list[tuple[str, str]],
    user_message: str,
) -> ModelReply:
    backend = settings.model_backend.lower().strip()
    if backend == "mock":
        return _mock_reply(user_message)
    if backend == "ollama":
        return await _ollama_reply(settings, system_prompt, history, user_message)
    raise ModelBackendError(
        f"Unknown JARVIS_MODEL_BACKEND={backend!r} (expected 'mock' or 'ollama')"
    )


def _mock_reply(user_message: str) -> ModelReply:
    started = time.perf_counter()
    text = (
        f'[mock backend] Message received: "{user_message}"\n\n'
        "Everything around this reply is real — sessions, SQLite persistence, "
        "trace ids, policy checks and audit events all executed. To talk to a "
        "real local model, set JARVIS_MODEL_BACKEND=ollama and "
        "JARVIS_OLLAMA_BASE_URL in .env (Ollama can run on your Mac)."
    )
    latency = max(1, int((time.perf_counter() - started) * 1000))
    return ModelReply(text=text, model="mock-echo", backend="mock", latency_ms=latency)


def build_ollama_payload(
    settings: Settings,
    system_prompt: str,
    history: list[tuple[str, str]],
    user_message: str,
) -> dict:
    """Build the request body for Ollama's /api/chat endpoint.

    Kept as a *pure* function (no network, no I/O) so tests can inspect the
    exact payload — the same payload a real model will receive.
    """
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    messages += [{"role": role, "content": content} for role, content in history]
    messages.append({"role": "user", "content": user_message})
    payload: dict = {
        "model": settings.ollama_model,
        "messages": messages,
        "stream": False,
    }
    # Only send `think` when explicitly configured: models without reasoning
    # modes must never see the field, and unset = the model's own default.
    if settings.ollama_think is not None:
        payload["think"] = settings.ollama_think
    return payload


async def _ollama_reply(
    settings: Settings,
    system_prompt: str,
    history: list[tuple[str, str]],
    user_message: str,
) -> ModelReply:
    url = settings.ollama_base_url.rstrip("/") + "/api/chat"
    payload = build_ollama_payload(settings, system_prompt, history, user_message)

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=settings.request_timeout_s) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.TimeoutException as exc:
        raise ModelBackendError(
            f"Ollama did not answer within {settings.request_timeout_s:.0f}s "
            f"({settings.ollama_model} @ {settings.ollama_base_url}). "
            "Is it running, and is the model pulled?"
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise ModelBackendError(
            f"Ollama returned HTTP {exc.response.status_code}: {exc.response.text[:200]}"
        ) from exc
    except httpx.HTTPError as exc:
        raise ModelBackendError(
            f"Cannot reach Ollama at {settings.ollama_base_url}: {exc}. "
            "Check the URL, that `ollama serve` is running, and any firewall in between."
        ) from exc
    latency_ms = int((time.perf_counter() - started) * 1000)

    try:
        text = data["message"]["content"]
    except (KeyError, TypeError) as exc:
        raise ModelBackendError(f"Unexpected Ollama response shape: {str(data)[:200]}") from exc

    return ModelReply(
        text=text,
        model=str(data.get("model", settings.ollama_model)),
        backend="ollama",
        latency_ms=latency_ms,
    )
