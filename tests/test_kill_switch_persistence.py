"""v0.5.1 H1: the kill switch survives restarts and fails closed.

Review acceptance, verbatim: "Persist state in SQLite... On state
error/corruption, deny tools and outbound actions. Audit changes; require
explicit re-enable. Test restart while disabled."

"Restart" in a test = a brand-new app instance over the SAME database file —
exactly what systemctl restart does to the process, minus the ceremony.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from services.core.app import create_app


def _restarted(settings) -> TestClient:
    """A fresh process over the same db file: the restart, simulated."""
    return TestClient(create_app(settings))


def test_engaged_switch_survives_restart(client, settings, admin_headers):
    r = client.post("/api/v1/admin/kill-switch", json={"enabled": True},
                    headers=admin_headers)
    assert r.json()["kill_switch"] is True and r.json()["persisted"] is True

    restarted = _restarted(settings)
    h = restarted.get("/health").json()
    assert h["kill_switch"] is True and h["status"] == "halted"
    # ...and it actually halts work in the new process, not just in /health:
    c = restarted.post("/api/v1/chat", json={"message": "hello?"})
    assert c.json()["detail"]["error"] == "kill_switch_active"
    t = restarted.post("/api/v1/tools/run",
                       json={"tool": "jarvis.status", "input": {}})
    assert t.json()["summary"] == "kill_switch"


def test_db_beats_env_default_no_silent_rearm(settings, admin_headers):
    """The .env default only SEEDS a virgin database. After that, a restart
    with a flipped .env must NOT silently change the safety state — resume
    is an explicit admin action, never a restart side effect."""
    settings.kill_switch_enabled = False
    c1 = _restarted(settings)
    assert c1.get("/health").json()["kill_switch"] is False  # seeded from env

    settings.kill_switch_enabled = True  # operator flips .env, restarts
    c2 = _restarted(settings)
    assert c2.get("/health").json()["kill_switch"] is False  # persisted 0 wins

    c2.post("/api/v1/admin/kill-switch", json={"enabled": True},
            headers=admin_headers)
    settings.kill_switch_enabled = False  # .env now says resume...
    c3 = _restarted(settings)
    assert c3.get("/health").json()["kill_switch"] is True  # ...DB says no


def test_state_read_error_fails_closed(client, app, admin_headers, monkeypatch):
    client.post("/api/v1/admin/kill-switch", json={"enabled": False},
                headers=admin_headers)
    assert client.get("/health").json()["kill_switch"] is False

    def boom():
        raise RuntimeError("database corrupted")

    monkeypatch.setattr(app.state.db, "get_kill_switch", boom)
    h = client.get("/health").json()
    assert h["kill_switch"] is True and h["status"] == "halted"
    t = client.post("/api/v1/tools/run", json={"tool": "jarvis.status", "input": {}})
    assert t.json()["summary"] == "kill_switch"
    c = client.post("/api/v1/chat", json={"message": "hi"})
    assert c.json()["detail"]["error"] == "kill_switch_active"


def test_resume_requires_persist_engage_does_not(client, app, admin_headers, monkeypatch):
    client.post("/api/v1/admin/kill-switch", json={"enabled": True},
                headers=admin_headers)

    def boom(key, value):
        raise RuntimeError("disk full")

    monkeypatch.setattr(app.state.db, "set_state", boom)
    r = client.post("/api/v1/admin/kill-switch", json={"enabled": False},
                    headers=admin_headers)
    assert r.status_code == 500
    assert r.json()["detail"]["error"] == "state_persist_failed"
    assert client.get("/health").json()["kill_switch"] is True  # resume refused

    r2 = client.post("/api/v1/admin/kill-switch", json={"enabled": True},
                     headers=admin_headers)
    assert r2.status_code == 500  # persistence failure is always reported...
    assert client.get("/health").json()["kill_switch"] is True  # ...but engaging still engages


def test_toggle_audit_records_persistence(client, app, admin_headers):
    client.post("/api/v1/admin/kill-switch", json={"enabled": True},
                headers=admin_headers)
    events = [e for e in app.state.db.recent_events(5)
              if e["event_type"] == "kill_switch_toggled"]
    assert events and events[0]["detail"] == {"enabled": True, "persisted": True}
    client.post("/api/v1/admin/kill-switch", json={"enabled": False},
                headers=admin_headers)  # leave the fixture disarmed
