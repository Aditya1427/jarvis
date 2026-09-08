"""Jarvis Voice service — local speech-to-text for blueprint v0.2.

Runs on the **Mac** (the machine with silicon to spare), not the Dell —
DR-001 again: put each workload where the hardware fits it. The Dell's
Jarvis Core proxies audio here over the LAN.

Endpoints:
    GET  /health   service + model name
    POST /stt      multipart field ``audio`` (wav / webm / opus / …) -> text

Design notes (teaching):
- ``faster_whisper`` is imported *inside* the lifespan on purpose: this module
  stays importable and testable on machines without the heavy dependency, and
  if the dependency is missing the service fails loudly **at boot**, not
  mysteriously at first request.
- The model is loaded once at startup ("warm at boot"), so the first real
  request never pays the cold-load tax you measured earlier.
- Audio lives only in RAM: read from the request, transcribed, discarded.
  Nothing touches disk. That is the privacy contract in policy.yaml.
"""
from __future__ import annotations

import io
import logging
import time
import wave
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("jarvis.voice")


class VoiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="JARVIS_VOICE_", extra="ignore")

    stt_model: str = "base.en"  # tiny.en (fastest) | base.en (sweet spot) | small.en (best)
    device: str = "cpu"         # CTranslate2 int8 on Apple Silicon CPU is plenty fast
    compute_type: str = "int8"
    host: str = "0.0.0.0"       # LAN-reachable so the Dell can call us
    port: int = 8100
    # Piper voice weights (git-ignored; fetch with scripts/fetch_piper_model.sh).
    # Relative to the repo root, which is where run_voice.sh starts us.
    tts_model_path: str = "models/piper/en_US-lessac-medium.onnx"


class TtsRequest(BaseModel):
    """Body of POST /tts.

    MUST live at module level: with ``from __future__ import annotations``,
    FastAPI resolves the ``req: TtsRequest`` hint in the *module globals*.
    A class defined inside create_app() is invisible there, FastAPI fails to
    see a Pydantic model, and silently downgrades the parameter to a query
    param -> every well-formed JSON body 422s (caught by step-6 probe,
    regression-tested in tests/test_voice_tts_binding.py).
    """

    text: str = Field(min_length=1, max_length=4000)


def create_app(settings: VoiceSettings | None = None) -> FastAPI:
    settings = settings or VoiceSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:  # fail at boot, with a sentence a human can act on
            raise RuntimeError(
                "faster-whisper is not installed in this venv — "
                "start the service with: bash scripts/run_voice.sh"
            ) from exc
        started = time.perf_counter()
        app.state.model = WhisperModel(
            settings.stt_model, device=settings.device, compute_type=settings.compute_type
        )
        app.state.stt_model = settings.stt_model
        log.info(
            "voice model loaded (warm at boot)",
            extra={"event": "stt_ready", "model": settings.stt_model,
                   "latency_ms": int((time.perf_counter() - started) * 1000)},
        )
        # --- TTS (optional at boot): no weights file = service runs STT-only ---
        app.state.tts = None
        tts_path = Path(settings.tts_model_path)
        if tts_path.exists():
            try:
                from piper import PiperVoice
                app.state.tts = PiperVoice.load(str(tts_path))
                log.info("piper voice loaded", extra={"event": "tts_ready", "path": str(tts_path)})
            except Exception as exc:  # noqa: BLE001 - deliberate: a TTS failure must never take STT down
                log.warning("piper load failed, TTS disabled: %s", exc)
        else:
            log.warning(
                "TTS weights missing at %s — run scripts/fetch_piper_model.sh, "
                "then restart this service", tts_path,
            )
        yield

    app = FastAPI(title="Jarvis Voice", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "service": "jarvis-voice",
            "model": getattr(app.state, "stt_model", settings.stt_model),
        }

    @app.post("/stt")
    async def stt(audio: UploadFile = File(...)) -> dict:
        data = await audio.read()
        if not data:
            return {"text": "", "latency_ms": 0, "model": settings.stt_model,
                    "language": None, "error": "empty_audio"}
        started = time.perf_counter()
        segments, info = app.state.model.transcribe(io.BytesIO(data))
        text = " ".join(seg.text for seg in segments).strip()
        latency_ms = int((time.perf_counter() - started) * 1000)
        log.info(
            "transcribed",
            extra={"event": "stt_done", "latency_ms": latency_ms,
                   "chars": len(text), "language": info.language},
        )
        return {
            "text": text,
            "latency_ms": latency_ms,
            "model": settings.stt_model,
            "language": info.language,
            "language_probability": round(getattr(info, "language_probability", 0.0), 2),
        }

    @app.post("/tts")
    async def tts(req: TtsRequest) -> Response:
        if app.state.tts is None:
            raise HTTPException(
                status_code=503,
                detail={"error": "tts_model_missing",
                        "hint": "on the Mac: bash scripts/fetch_piper_model.sh, "
                                "then restart the voice service"},
            )
        buf = io.BytesIO()
        started = time.perf_counter()
        with wave.open(buf, "wb") as wf:
            app.state.tts.synthesize_wav(req.text, wf)
        latency_ms = int((time.perf_counter() - started) * 1000)
        log.info("synthesized", extra={"event": "tts_done", "latency_ms": latency_ms,
                                       "chars": len(req.text)})
        return Response(
            content=buf.getvalue(),
            media_type="audio/wav",
            headers={"X-TTS-Latency-Ms": str(latency_ms)},
        )

    return app
