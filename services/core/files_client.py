"""HTTP client for the Mac Files agent (v0.5 beat 2).

The Dell core calls the Mac agent over the tailnet the same way it calls
the voice service: a thin typed client, errors unified into one exception
so the tool layer can narrate failures without leaking transport detail.

Sync on purpose: tool handlers run synchronously inside the gateway, and
a files call is a short, bounded request — the same trade the voice
proxy makes for audio.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger("jarvis.files_client")


class FilesBackendError(Exception):
    """The Files agent is unreachable or refused — one error type, like
    VoiceBackendError, so policy and narration stay transport-agnostic."""


def _call(method: str, base: str, url: str, **kw) -> dict:
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.request(method, base.rstrip("/") + url, **kw)
    except httpx.HTTPError as exc:
        raise FilesBackendError(f"files agent unreachable: {exc}") from exc
    if resp.status_code >= 400:
        raise FilesBackendError(f"files agent {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def list_dir(base: str, path: str = "", limit: int = 200) -> dict:
    return _call("GET", base, "/list", params={"path": path, "limit": limit})


def read_file(base: str, path: str) -> dict:
    return _call("GET", base, "/read", params={"path": path})


def write_file(base: str, path: str, content: str, mode: str = "overwrite") -> dict:
    return _call("POST", base, "/write",
                 json={"path": path, "content": content, "mode": mode})
