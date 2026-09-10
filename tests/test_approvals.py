"""v0.4 beat 2: the confirm gate — approvals with expiry, single-use, input-matched.

The safety property under test: a confirm-gated tool can ONLY run when a
human approved *this exact action* (same tool, same inputs), recently
(unexpired), and not yet spent (single-use). Every other path refuses.
"""
from __future__ import annotations

import sqlite3

from services.core.policy import PolicyEngine, PolicyDecision

NOTE = {"tool": "memory.note", "input": {"text": "the confirm gate works"}}


def _run(client, **extra):
    body = dict(NOTE)
    body.update(extra)
    return client.post("/api/v1/tools/run", json=body)


def test_confirm_files_approval_and_skips_handler(client, app):
    r = _run(client)
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "confirmation_required"
    assert body["approval_id"] and body["expires_at"]
    assert body["detail"]["would_run_with"] == NOTE["input"]  # preview, not action
    pending = app.state.db.list_approvals(status="pending")
    assert len(pending) == 1 and pending[0]["tool_name"] == "memory.note"
    assert app.state.db.list_notes() == []  # handler never ran


def test_approve_then_run_consumes_approval(client, app):
    approval_id = _run(client).json()["approval_id"]
    d = client.post(f"/api/v1/approvals/{approval_id}/decide", json={"approve": True})
    assert d.status_code == 200 and d.json()["status"] == "approved"
    r = _run(client, approval_id=approval_id)
    assert r.json()["status"] == "ok"
    notes = app.state.db.list_notes()
    assert len(notes) == 1 and notes[0]["source"] == "tool"
    # single-use: the same approval cannot spend twice
    r2 = _run(client, approval_id=approval_id)
    assert r2.json()["status"] == "denied"
    assert r2.json()["summary"] == "approval_consumed"
    assert len(app.state.db.list_notes()) == 1  # still exactly one note


def test_deny_blocks_run(client, app):
    approval_id = _run(client).json()["approval_id"]
    client.post(f"/api/v1/approvals/{approval_id}/decide", json={"approve": False})
    r = _run(client, approval_id=approval_id)
    assert r.json()["status"] == "denied" and r.json()["summary"] == "approval_denied"
    assert app.state.db.list_notes() == []


def test_undecided_approval_does_not_run(client):
    approval_id = _run(client).json()["approval_id"]
    r = _run(client, approval_id=approval_id)
    assert r.json()["summary"] == "approval_pending"


def test_expired_approval_refused(client, app):
    approval_id = _run(client).json()["approval_id"]
    client.post(f"/api/v1/approvals/{approval_id}/decide", json={"approve": True})
    # rewind the clock on this row: expiry must bite even after approval
    with sqlite3.connect(app.state.db.path) as conn:
        conn.execute("UPDATE approval_requests SET expires_at = '2000-01-01T00:00:00'"
                     " WHERE approval_id = ?", (approval_id,))
    r = _run(client, approval_id=approval_id)
    assert r.json()["summary"] == "approval_expired"
    assert app.state.db.list_notes() == []


def test_input_mismatch_refused(client, app):
    approval_id = _run(client).json()["approval_id"]
    client.post(f"/api/v1/approvals/{approval_id}/decide", json={"approve": True})
    r = client.post("/api/v1/tools/run", json={
        "tool": "memory.note",
        "input": {"text": "something the human never saw"},
        "approval_id": approval_id,
    })
    assert r.json()["summary"] == "approval_mismatch"
    assert app.state.db.list_notes() == []


def test_unknown_approval_refused(client):
    r = _run(client, approval_id="doesnotexist")
    assert r.json()["summary"] == "approval_not_found"


def test_dry_run_of_confirm_tool_needs_no_approval(client, app):
    r = _run(client, dry_run=True)
    assert r.json()["status"] == "dry_run"
    assert app.state.db.list_approvals(status="pending") == []  # nothing filed


def test_kill_switch_outranks_confirm(client, admin_headers, app):
    client.post("/api/v1/admin/kill-switch", json={"enabled": True}, headers=admin_headers)
    r = _run(client)
    assert r.json()["summary"] == "kill_switch"
    assert app.state.db.list_approvals(status="pending") == []


def test_policy_engine_speaks_confirm():
    engine = PolicyEngine({"capabilities": {
        "x.act": {"risk": "medium", "decision": "confirm"}}})
    decision = engine.check("x.act")
    assert isinstance(decision, PolicyDecision)
    assert decision.decision == "confirm"
    assert not engine.allowed("x.act")  # confirm is not allow
