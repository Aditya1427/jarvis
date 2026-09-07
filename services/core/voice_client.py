"""Client for the Jarvis Voice microservice (STT) that runs on the Mac.

Same philosophy as model_backend.py: one narrow seam, actionable errors.
The core never talks to faster-whisper directly — it talks to a service,
so the STT engine can be swapped (whisper.cpp, Kokoro-STT, …) without
touching a line of core code.
"""
from __future__ import annotations

import httpx

from .config import Settings


class VoiceBackendError(RuntimeError):
    """The voice service is unreachable, slow, or misbehaving."""


async def speak_text(settings: Settings, text: str) -> bytes:
    """Ask the voice service to synthesize speech; returns raw WAV bytes."""
    url = settings.voice_base_url.rstrip("/") + "/tts"
    try:
        async with httpx.AsyncClient(timeout=settings.voice_timeout_s) as client:
            resp = await client.post(url, json={"text": text})
            if resp.status_code == 503:
                raise VoiceBackendError(
                    "TTS model not loaded on the voice service — "
                    "run scripts/fetch_piper_model.sh on the Mac and restart it"
                )
            resp.raise_for_status()
            return resp.content
    except httpx.TimeoutException as exc:
        raise VoiceBackendError(
            f"Voice service TTS timed out after {settings.voice_timeout_s:.0f}s at {url}"
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise VoiceBackendError(
            f"Voice service TTS returned HTTP {exc.response.status_code}: "
            f"{exc.response.text[:200]}"
        ) from exc
    except httpx.HTTPError as exc:
        raise VoiceBackendError(
            f"Cannot reach voice service TTS at {url}: {exc}"
        ) from exc


async def transcribe_audio(
    settings: Settings,
    audio_bytes: bytes,
    filename: str,
    content_type: str,
) -> dict:
    url = settings.voice_base_url.rstrip("/") + "/stt"
    files = {"audio": (filename, audio_bytes, content_type)}
    try:
        async with httpx.AsyncClient(timeout=settings.voice_timeout_s) as client:
            resp = await client.post(url, files=files)
            resp.raise_for_status()
            return resp.json()
    except httpx.TimeoutException as exc:
        raise VoiceBackendError(
            f"Voice service timed out after {settings.voice_timeout_s:.0f}s at {url}"
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise VoiceBackendError(
            f"Voice service returned HTTP {exc.response.status_code}: "
            f"{exc.response.text[:200]}"
        ) from exc
    except httpx.HTTPError as exc:
        raise VoiceBackendError(
            f"Cannot reach voice service at {url}: {exc}. "
            "Is scripts/run_voice.sh running on the Mac, and is "
            "JARVIS_VOICE_BASE_URL pointing at the Mac's LAN IP?"
        ) from exc
