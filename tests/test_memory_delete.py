"""Memory beat 3: consent & retention — deletion is real, audited (id only),
and the evidence seam honestly forgets. The last test in this file IS the
v0.3 acceptance demo, codified: seed -> chat cites -> revoke -> chat forgets.
"""
import json


def _seed_note(client, text, tags=None):
    r = client.post("/api/v1/notes", json={"text": text, "tags": tags or []})
    assert r.status_code == 201
    return r.json()["note_id"]


def test_delete_removes_note_permanently(client):
    note_id = _seed_note(client, "Temporary experiment note.", ["temp"])
    r = client.delete(f"/api/v1/notes/{note_id}")
    assert r.status_code == 200
    assert r.json() == {"note_id": note_id, "deleted": True}
    listing = client.get("/api/v1/notes").json()
    assert listing["count"] == 0


def test_delete_unknown_note_is_404(client):
    r = client.delete("/api/v1/notes/doesnotexist")
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "unknown_note"


def test_delete_is_audited_id_only(client):
    note_id = _seed_note(client, "Secret recipe for chai.", ["private"])
    client.delete(f"/api/v1/notes/{note_id}")
    events = client.app.state.db.recent_events(20)
    assert "note_deleted" in [e["event_type"] for e in events]
    dumped = json.dumps(events, default=str)
    assert note_id in dumped                # which memory was revoked: logged
    assert "Secret recipe" not in dumped    # its contents: never copied


def test_deleted_memory_is_honestly_forgotten(client):
    # v0.3 acceptance demo, as code:
    note_id = _seed_note(client, "Together we build Jarvis, version by version.", ["milestone"])

    r1 = client.post("/api/v1/chat", json={"message": "what did we build together"})
    assert r1.json()["memory_note_ids"] == [note_id]          # remembers, with provenance

    assert client.delete(f"/api/v1/notes/{note_id}").status_code == 200

    r2 = client.post("/api/v1/chat", json={"message": "what did we build together"})
    body = r2.json()
    assert body["memory_note_ids"] == []                      # revoked memory is gone...
    assert "APPROVED PROJECT MEMORY" not in body["reply"]     # ...so nothing is injected...
    # ...and the model is left with no source: exactly the honest-amnesia state
    # the citation contract tells it to admit rather than paper over.
