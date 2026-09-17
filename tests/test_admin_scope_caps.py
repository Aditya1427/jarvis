"""v0.5.1 H4: admin-token scope + resource caps.

Two doctrines under test:
- The thumb carries identity: deciding an approval requires the admin token;
  a failed attempt changes nothing and leaves an audit trace naming the
  endpoint; a successful one records WHO decided ("admin-token", not the
  anonymous "ui-user" of old).
- Cheap exhaustion guards: write content, audio uploads, and the open-task
  list all have ceilings — refused with named errors, before any damage.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import services.core.files_client as fc
from services.core.app import create_app
from services.core.config import Settings
from services.core.files_client import FilesBackendError

TEST_ADMIN_TOKEN = "test-admin-token"  # same value conftest wires into settings


def _capped_app(tmp_path, **caps):
    """An app with overridden caps; its client carries the admin token."""
    s = Settings(_env_file=None, environment="test",
                 db_path=tmp_path / "caps.db",
                 admin_token=TEST_ADMIN_TOKEN, model_backend="mock", **caps)
    app = create_app(s)
    c = TestClient(app)
    c.headers.update({"X-Admin-Token": TEST_ADMIN_TOKEN})
    return app, c


def _file_approval(client, path="t.md", content="x"):
    """File a files.write approval (filing itself needs no token)."""
    first = client.post("/api/v1/tools/run", json={
        "tool": "files.write",
        "input": {"path": path, "content": content, "mode": "overwrite"}}).json()
    assert first["status"] == "confirmation_required"
    return first["approval_id"]


# --- identity on the thumb ----------------------------------------------------

def test_decide_without_token_refused_and_leaves_pending(client, app):
    aid = _file_approval(client)
    bare = TestClient(app)  # no header on purpose
    r = bare.post(f"/api/v1/approvals/{aid}/decide", json={"approve": True})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "invalid_admin_token"
    # failed auth must decide nothing and spend nothing
    rows = [a for a in client.get("/api/v1/approvals").json()
            if a["approval_id"] == aid]
    assert rows[0]["status"] == "pending"


def test_decide_with_wrong_token_refused_and_audited(client, app):
    aid = _file_approval(client)
    bad = TestClient(app)
    bad.headers.update({"X-Admin-Token": "not-the-token"})
    r = bad.post(f"/api/v1/approvals/{aid}/decide", json={"approve": True})
    assert r.status_code == 403
    fails = [e for e in app.state.db.recent_events(10)
             if e["event_type"] == "admin_auth_failed"]
    assert fails and fails[0]["detail"]["endpoint"] == "approval-decide"


def test_decide_with_token_records_identity(client):
    aid = _file_approval(client)
    r = client.post(f"/api/v1/approvals/{aid}/decide", json={"approve": True})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "approved"
    assert body["decided_by"] == "admin-token"  # was the anonymous "ui-user"


# --- the caps -----------------------------------------------------------------

def test_files_write_over_cap_refused_before_agent(tmp_path, monkeypatch):
    app, c = _capped_app(tmp_path, max_write_bytes=64)
    calls: list[str] = []

    def read_file(base, path):
        raise FilesBackendError("files agent 404: not_found")

    def write_file(base, path, content, mode="overwrite"):
        calls.append(path)
        return {"path": path, "mode": mode, "bytes_written": len(content),
                "existed": False, "previous_bytes": 0}

    monkeypatch.setattr(fc, "read_file", read_file)
    monkeypatch.setattr(fc, "write_file", write_file)

    inp = {"path": "x.md", "content": "y" * 65, "mode": "overwrite"}
    aid = _file_approval(c, path="x.md", content="y" * 65)
    c.post(f"/api/v1/approvals/{aid}/decide", json={"approve": True})
    done = c.post("/api/v1/tools/run", json={
        "tool": "files.write", "input": inp, "approval_id": aid}).json()
    assert done["status"] == "error"
    assert done["reason"] == "content_too_large"
    assert calls == []  # refused core-side; the agent never saw it


def test_catalogue_publishes_the_write_cap(settings):
    prompt = create_app(settings).state.system_prompt
    assert "200000" in prompt  # the ceiling is visible vocabulary


def test_transcribe_over_audio_cap_refused(tmp_path):
    app, c = _capped_app(tmp_path, max_audio_bytes=10)
    r = c.post("/api/v1/voice/transcribe",
               files={"audio": ("a.webm", b"0123456789X", "audio/webm")})
    assert r.status_code == 413
    assert r.json()["detail"]["error"] == "audio_too_large"
    assert r.json()["detail"]["max_bytes"] == 10


def test_open_task_cap_gates_and_reopens(tmp_path):
    app, c = _capped_app(tmp_path, max_open_tasks=2)
    assert c.post("/api/v1/tasks", json={"text": "one"}).status_code == 201
    assert c.post("/api/v1/tasks", json={"text": "two"}).status_code == 201
    r = c.post("/api/v1/tasks", json={"text": "three"})
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "too_many_open_tasks"
    # finishing a task reopens the gate — the cap bounds OPEN work, not history
    tasks = c.get("/api/v1/tasks", params={"status": "open"}).json()["tasks"]
    c.patch(f"/api/v1/tasks/{tasks[0]['task_id']}", json={"status": "done"})
    assert c.post("/api/v1/tasks", json={"text": "three"}).status_code == 201
