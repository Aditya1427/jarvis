"""Regression test: the REAL voice app's /tts must accept a JSON body.

Why this file exists (incident, v0.2): TtsRequest was defined *inside*
create_app(). With ``from __future__ import annotations`` FastAPI resolves
type hints against the module globals, never saw the model, and downgraded
``req`` to a query parameter — every well-formed request 422'd. The mocked
seam tests could not catch it (mocks prove the wiring, not the thing), so
this test boots the actual app and fires the actual request shape.

faster-whisper is stubbed only if absent, so the test runs in the dev venv;
the TTS weights path is pointed at a guaranteed-missing file, so the outcome
is deterministic (503 model-missing) on any machine, with or without Piper.
"""
import sys
import types

from fastapi.testclient import TestClient


def test_tts_route_binds_json_body(monkeypatch):
    if "faster_whisper" not in sys.modules:
        fake = types.ModuleType("faster_whisper")

        class _FakeWhisperModel:
            def __init__(self, *args, **kwargs):
                pass

        fake.WhisperModel = _FakeWhisperModel
        monkeypatch.setitem(sys.modules, "faster_whisper", fake)

    from services.voice.app import VoiceSettings, create_app

    settings = VoiceSettings(tts_model_path="models/__missing_for_test__.onnx")
    with TestClient(create_app(settings)) as client:
        r = client.post("/tts", json={"text": "hello jarvis"})
        # the regression: 422 with loc ["query","req"] means the body model
        # failed to bind; a healthy app answers 503 (weights absent by design)
        assert r.status_code != 422, f"body model did not bind: {r.text}"
        assert r.status_code == 503
        assert r.json()["detail"]["error"] == "tts_model_missing"
