"""v0.4 tool gateway, beat 1: registry, typed schemas, dry-run, audit.

The constitution under test: "No tool can run unless registered and
classified." Every refusal is as important as every success — a safety
gate that fails open is worse than no gate.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from services.core.app import create_app
from services.core.tools import ToolError, ToolRegistry, ToolSpec


def test_tools_list_publishes_catalogue(client):
    r = client.get("/api/v1/tools")
    assert r.status_code == 200
    specs = r.json()
    assert {s["name"] for s in specs} == {
        "jarvis.status", "memory.search", "notes.list", "memory.note",
        "files.list", "files.read", "files.write",
        "tasks.add", "tasks.list", "tasks.done"}
    search = next(s for s in specs if s["name"] == "memory.search")
    assert search["risk"] == "low"
    assert search["capability"] == "tool.memory.search"
    assert "query" in search["input_schema"]["properties"]
    assert search["rollback"]  # every tool answers "how do I undo it?"


def test_dry_run_passes_gates_but_skips_handler(client):
    r = client.post("/api/v1/tools/run", json={
        "tool": "memory.search", "input": {"query": "anything"}, "dry_run": True})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "dry_run"
    assert body["detail"]["would_run_with"] == {"query": "anything"}
    assert "rollback" in body["detail"]
    assert "notes" not in (body["detail"] or {})  # handler output absent


def test_real_run_returns_results(client):
    client.post("/api/v1/notes", json={"text": "tailscale mesh beats port forwarding", "tags": ["net"]})
    r = client.post("/api/v1/tools/run", json={
        "tool": "memory.search", "input": {"query": "tailscale"}})
    body = r.json()
    assert body["status"] == "ok"
    assert body["detail"]["count"] >= 1
    assert body["detail"]["notes"][0]["text"].startswith("tailscale")


def test_unregistered_tool_denied_and_audited(client, app):
    r = client.post("/api/v1/tools/run", json={"tool": "shell.run", "input": {}})
    assert r.status_code == 200  # a refusal is a decision, not a server error
    body = r.json()
    assert body["status"] == "denied"
    assert body["summary"] == "tool_not_registered"
    calls = app.state.db.recent_tool_calls()
    assert any(c["tool_name"] == "shell.run" and c["status"] == "denied" for c in calls)


def test_schema_violation_is_422_with_problems(client):
    r = client.post("/api/v1/tools/run", json={"tool": "memory.search", "input": {}})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["error"] == "schema_invalid"
    assert any("query" in p for p in detail["problems"])
    r2 = client.post("/api/v1/tools/run", json={
        "tool": "memory.search", "input": {"query": "x", "limit": True}})
    assert r2.status_code == 422  # JSON true is not an integer


def test_policy_denial_blocks_registered_tool(settings, tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        "version: 9\ndefault_decision: deny\ncapabilities:\n"
        "  tools.list:\n    risk: low\n    decision: allow\n",
        encoding="utf-8",
    )
    settings.policy_path = policy
    client = TestClient(create_app(settings))
    r = client.post("/api/v1/tools/run", json={"tool": "notes.list", "input": {}})
    body = r.json()
    assert body["status"] == "denied"
    assert body["summary"] == "policy:deny"  # default decision, verbatim


def test_kill_switch_pauses_tools(client, admin_headers):
    client.post("/api/v1/admin/kill-switch", json={"enabled": True}, headers=admin_headers)
    r = client.post("/api/v1/tools/run", json={"tool": "jarvis.status", "input": {}})
    body = r.json()
    assert body["status"] == "denied"
    assert body["summary"] == "kill_switch"


def test_audit_tables_capture_run_and_decision(client, app):
    client.post("/api/v1/tools/run", json={"tool": "jarvis.status", "input": {}})
    calls = app.state.db.recent_tool_calls()
    assert calls and calls[0]["tool_name"] == "jarvis.status"
    assert calls[0]["status"] == "ok" and calls[0]["dry_run"] == 0
    decisions = app.state.db.recent_policy_decisions()
    assert any(d["capability_id"] == "tool.jarvis.status" and d["decision"] == "allow"
               and d["policy_version"] == app.state.policy.version for d in decisions)


def test_registry_unit_dry_run_flag_and_unknown():
    called: list[int] = []
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="t", description="d", capability="c", risk="low",
        input_schema={"properties": {}, "required": []}, rollback="r",
        handler=lambda st, p: called.append(1) or {"summary": "x"},
    ))

    class BareState:  # no db: the registry must tolerate audit-less unit runs
        db = None

    out = registry.run(BareState(), "trace", "t", {}, dry_run=True)
    assert out.status == "dry_run" and called == []
    out = registry.run(BareState(), "trace", "t", {}, dry_run=False)
    assert out.status == "ok" and called == [1]
    with pytest.raises(ToolError):
        registry.run(BareState(), "trace", "nope", {}, dry_run=False)
