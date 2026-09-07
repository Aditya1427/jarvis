"""Core's voice proxy route, tested WITHOUT any voice service running.

The route's dependency (the Mac voice service) is monkeypatched away, so
these tests verify the parts we own: policy gate, empty-audio validation,
error mapping to 502, and audit events. Same pattern as the model-backend
tests — test the seams, not the internet.
"""
from services.core import voice_client


def _patch_voice(monkeypatch, result=None, error=None):
    async def fake(settings, audio_bytes, filename, content_type):
        if error:
            raise voice_client.VoiceBackendError(error)
        return result

    monkeypatch.setattr("services.core.routes.transcribe_audio", fake)


def _post_clip(client, payload=b"fake-audio-bytes"):
    return client.post(
        "/api/v1/voice/transcribe",
        files={"audio": ("clip.webm", payload, "audio/webm")},
    )


def test_voice_transcribe_happy_path(client, monkeypatch):
    _patch_voice(monkeypatch, result={
        "text": "hello jarvis", "latency_ms": 42, "model": "base.en",
        "language": "en", "language_probability": 0.97,
    })
    r = _post_clip(client)
    assert r.status_code == 200
    assert r.json()["text"] == "hello jarvis"
    events = [e["event_type"] for e in client.app.state.db.recent_events(20)]
    assert "voice.transcribed" in events


def test_voice_transcribe_backend_down_is_502(client, monkeypatch):
    _patch_voice(monkeypatch, error="voice service asleep")
    r = _post_clip(client)
    assert r.status_code == 502
    assert r.json()["detail"]["error"] == "voice_backend_unavailable"
    events = [e["event_type"] for e in client.app.state.db.recent_events(20)]
    assert "voice.failed" in events


def test_voice_transcribe_empty_audio_is_422(client, monkeypatch):
    _patch_voice(monkeypatch, result={"text": ""})
    assert _post_clip(client, payload=b"").status_code == 422


def test_policy_allows_voice_transcribe(client):
    body = client.get("/api/v1/policy").json()
    assert body["capabilities"]["voice.transcribe"]["decision"] == "allow"


def test_voice_speak_happy_path(client, monkeypatch):
    async def fake(settings, text):
        return b"RIFF-fake-wav-bytes"

    monkeypatch.setattr("services.core.routes.speak_text", fake)
    r = client.post("/api/v1/voice/speak", json={"text": "hello from jarvis"})
    assert r.status_code == 200
    assert r.content == b"RIFF-fake-wav-bytes"
    assert r.headers["content-type"].startswith("audio/wav")
    events = [e["event_type"] for e in client.app.state.db.recent_events(20)]
    assert "voice.spoke" in events


def test_voice_speak_backend_down_is_502(client, monkeypatch):
    async def fake(settings, text):
        raise voice_client.VoiceBackendError("no piper weights on the Mac")

    monkeypatch.setattr("services.core.routes.speak_text", fake)
    r = client.post("/api/v1/voice/speak", json={"text": "hello"})
    assert r.status_code == 502
    assert r.json()["detail"]["error"] == "voice_backend_unavailable"


def test_voice_speak_rejects_empty_text(client):
    assert client.post("/api/v1/voice/speak", json={"text": ""}).status_code == 422
