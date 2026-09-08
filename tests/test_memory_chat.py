"""Memory beat 2: chat consults the seam, cites provenance, stays honest.

Testing trick worth remembering: the mock backend echoes the user turn it
receives. Built in v0.1 for determinism, today it is a prompt X-ray —
anything chat injects shows up verbatim in `reply`, so these tests assert
EXACTLY what a real model would be shown, with no model in the loop.
"""
import json


def _seed_note(client, text, tags=None):
    r = client.post("/api/v1/notes", json={"text": text, "tags": tags or []})
    assert r.status_code == 201
    return r.json()["note_id"]


def test_chat_injects_evidence_and_shows_provenance(client):
    note_id = _seed_note(client, "Together we build Jarvis, version by version.", ["milestone"])
    r = client.post("/api/v1/chat", json={"message": "what did we build together"})
    assert r.status_code == 200
    body = r.json()
    # provenance is machine-readable in the response...
    assert body["memory_note_ids"] == [note_id]
    # ...and the fenced block (with citation contract) reached the model turn
    assert "APPROVED PROJECT MEMORY" in body["reply"]     # mock echoes the turn
    assert f"[note:{note_id}]" in body["reply"]
    assert "say you have no source" in body["reply"]


def test_chat_without_relevant_memory_stays_byte_clean(client):
    _seed_note(client, "Tomatoes need sunlight and water.", ["garden"])
    r = client.post("/api/v1/chat", json={"message": "quantum flux capacitor"})
    body = r.json()
    assert body["memory_note_ids"] == []
    assert "APPROVED PROJECT MEMORY" not in body["reply"]


def test_database_keeps_raw_message_not_augmented_turn(client):
    _seed_note(client, "Together we build Jarvis, version by version.", ["milestone"])
    sid = client.post("/api/v1/chat", json={"message": "what did we build"}).json()["session_id"]
    msgs = client.get(f"/api/v1/sessions/{sid}/messages").json()
    stored_user = [m["content"] for m in msgs if m["role"] == "user"]
    # evidence is derived data: storage keeps exactly what the human typed
    assert stored_user == ["what did we build"]


def test_memory_kill_switch(client, monkeypatch):
    _seed_note(client, "Together we build Jarvis, version by version.", ["milestone"])
    monkeypatch.setattr(client.app.state.settings, "memory_enabled", False)
    body = client.post("/api/v1/chat", json={"message": "what did we build"}).json()
    assert body["memory_note_ids"] == []
    assert "APPROVED PROJECT MEMORY" not in body["reply"]


def test_policy_denial_degrades_chat_never_blocks_it(client, monkeypatch):
    _seed_note(client, "Together we build Jarvis, version by version.", ["milestone"])
    real_check = client.app.state.policy.check

    def fake_check(capability):
        if capability == "memory.retrieve":
            from types import SimpleNamespace
            return SimpleNamespace(decision="block", risk="low", note="test denial")
        return real_check(capability)

    monkeypatch.setattr(client.app.state.policy, "check", fake_check)
    r = client.post("/api/v1/chat", json={"message": "what did we build"})
    assert r.status_code == 200                 # chat still works...
    assert r.json()["memory_note_ids"] == []    # ...just without memory


def test_memory_injection_is_audited_metadata_only(client):
    note_id = _seed_note(client, "Together we build Jarvis, version by version.", ["milestone"])
    client.post("/api/v1/chat", json={"message": "what did we build together"})
    events = client.app.state.db.recent_events(20)
    assert "memory.injected" in [e["event_type"] for e in events]
    dumped = json.dumps(events, default=str)
    assert note_id in dumped                                    # which notes: yes
    assert "Together we build Jarvis, version by version." not in dumped  # their text: no
