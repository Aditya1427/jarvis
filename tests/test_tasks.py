"""v0.5 beat 3: project tasks — the third DoD clause, behind the same gates.

Low band by argument, not by convenience: every task change reverses
(DELETE undoes add, PATCH open undoes done), which is exactly the §4
criterion that separates tasks.done (low/allow) from files.write
(medium/confirm).
"""
from __future__ import annotations

import pytest


def test_task_rest_roundtrip_add_list_done_reopen(client):
    r = client.post("/api/v1/tasks", json={"text": "ship v0.5"})
    assert r.status_code == 201
    task = r.json()
    assert task["status"] == "open" and task["task_id"] >= 1
    listed = client.get("/api/v1/tasks", params={"status": "open"}).json()
    assert listed["count"] == 1 and listed["tasks"][0]["text"] == "ship v0.5"
    done = client.patch(f"/api/v1/tasks/{task['task_id']}", json={"status": "done"})
    assert done.json()["status"] == "done"
    assert client.get("/api/v1/tasks", params={"status": "open"}).json()["count"] == 0
    reopened = client.patch(f"/api/v1/tasks/{task['task_id']}", json={"status": "open"})
    assert reopened.json()["status"] == "open"  # done is reversible: the low-band argument


def test_task_rest_delete_and_404s(client):
    task = client.post("/api/v1/tasks", json={"text": "temporary"}).json()
    r = client.delete(f"/api/v1/tasks/{task['task_id']}")
    assert r.json() == {"task_id": task["task_id"], "deleted": True}
    assert client.delete(f"/api/v1/tasks/{task['task_id']}").status_code == 404
    assert client.patch(f"/api/v1/tasks/{task['task_id']}",
                        json={"status": "done"}).status_code == 404


def test_tool_tasks_add_autoruns_low_band(client):
    r = client.post("/api/v1/tools/run", json={
        "tool": "tasks.add", "input": {"text": "write the eval card"}})
    body = r.json()
    assert body["status"] == "ok"  # low/allow: no thumb needed, undo exists
    assert body["detail"]["task"]["text"] == "write the eval card"


def test_tool_tasks_list_returns_narratable_text(client):
    client.post("/api/v1/tools/run", json={
        "tool": "tasks.add", "input": {"text": "first"}})
    r = client.post("/api/v1/tools/run", json={
        "tool": "tasks.list", "input": {"status": "open"}})
    body = r.json()
    assert body["status"] == "ok"
    assert "[open] first" in body["detail"]["text"]  # second-pass-ready


def test_tool_tasks_done_unknown_id_is_tool_error(client):
    r = client.post("/api/v1/tools/run", json={
        "tool": "tasks.done", "input": {"task_id": 999}})
    body = r.json()
    assert body["status"] == "error"
    assert "unknown task" in (body["reason"] or "")


def test_tasks_catalogue_rides_the_prompt(settings):
    from services.core.app import create_app
    prompt = create_app(settings).state.system_prompt
    for name in ("tasks.add", "tasks.list", "tasks.done"):
        assert name in prompt
    assert "status (one of: open, done)" in prompt  # beat 2.1 enum publishing at work


def test_tasks_policy_denial_when_capability_missing(settings, tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        "version: 8\ndefault_decision: deny\ncapabilities:\n"
        "  tools.list:\n    risk: low\n    decision: allow\n",
        encoding="utf-8",
    )
    settings.policy_path = policy
    from fastapi.testclient import TestClient
    from services.core.app import create_app
    client = TestClient(create_app(settings))
    r = client.post("/api/v1/tools/run", json={
        "tool": "tasks.add", "input": {"text": "blocked"}})
    assert r.json()["summary"] == "policy:deny"


def test_tasks_done_forgives_digit_string(client):
    """Field discovery (v0.5 beat 3.1): chat speaks in text — the model
    proposed task_id="1". Coercion at the edge; the contract stays strict."""
    added = client.post("/api/v1/tools/run", json={
        "tool": "tasks.add", "input": {"text": "coercion lap"}}).json()
    task_id = added["detail"]["task"]["task_id"]
    r = client.post("/api/v1/tools/run", json={
        "tool": "tasks.done", "input": {"task_id": str(task_id)}})
    body = r.json()
    assert body["status"] == "ok"
    assert body["detail"]["task"]["status"] == "done"


def test_tasks_done_still_rejects_garbage(client):
    r = client.post("/api/v1/tools/run", json={
        "tool": "tasks.done", "input": {"task_id": "not-a-number"}})
    assert r.status_code == 422  # schema violations are a distinct HTTP verdict
    detail = r.json()["detail"]
    assert detail["error"] == "schema_invalid"
    assert any("task_id" in p for p in detail["problems"])


def test_prompt_catalogue_publishes_types(settings):
    from services.core.app import create_app
    prompt = create_app(settings).state.system_prompt
    assert "task_id (integer)" in prompt
