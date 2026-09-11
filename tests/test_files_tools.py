"""v0.5 beat 2: file tools behind the gates — client stubbed, gates real.

The Files agent itself is tested in test_files_agent.py (boundary); here
the question is whether the CORE treats file tools like every other tool:
registered, policy-gated, confirm-gated for writes, snapshotted for
rollback, narrated (and second-pass summarised) in chat.
"""
from __future__ import annotations

import pytest

import services.core.files_client as fc
import services.core.routes as routes_mod
from services.core.files_client import FilesBackendError
from services.core.model_backend import ModelReply


@pytest.fixture()
def stub_agent(monkeypatch):
    """An in-memory Files agent: one file, writable, remember everything."""
    store: dict[str, str] = {}

    def list_dir(base, path="", limit=200):
        entries = [{"path": k, "name": k, "type": "file",
                    "size": len(v), "mtime": 0} for k, v in store.items()
                   if k.startswith((path or "") )]
        return {"path": path or "", "count": len(entries), "entries": entries}

    def read_file(base, path):
        if path not in store:
            raise FilesBackendError("agent 404: not_found")
        text = store[path]
        return {"path": path, "bytes": len(text), "truncated": False, "text": text}

    def write_file(base, path, content, mode="overwrite"):
        existed = path in store
        previous = len(store.get(path, ""))
        if mode == "append":
            store[path] = store.get(path, "") + content
        else:
            store[path] = content
        return {"path": path, "mode": mode, "bytes_written": len(content),
                "existed": existed, "previous_bytes": previous}

    monkeypatch.setattr(fc, "list_dir", list_dir)
    monkeypatch.setattr(fc, "read_file", read_file)
    monkeypatch.setattr(fc, "write_file", write_file)
    return store


def test_files_read_tool_returns_text(client, stub_agent):
    stub_agent["notes/hello.md"] = "hello from the allowed folder"
    r = client.post("/api/v1/tools/run", json={
        "tool": "files.read", "input": {"path": "notes/hello.md"}})
    body = r.json()
    assert body["status"] == "ok"
    assert body["detail"]["text"] == "hello from the allowed folder"


def test_files_write_is_confirm_gated_and_snapshots(client, app, stub_agent):
    stub_agent["doc.md"] = "version one"
    first = client.post("/api/v1/tools/run", json={
        "tool": "files.write",
        "input": {"path": "doc.md", "content": "version two"}})
    body = first.json()
    assert body["status"] == "confirmation_required"
    assert stub_agent["doc.md"] == "version one"  # untouched until a human says yes
    approval_id = body["approval_id"]
    client.post(f"/api/v1/approvals/{approval_id}/decide", json={"approve": True})
    second = client.post("/api/v1/tools/run", json={
        "tool": "files.write",
        "input": {"path": "doc.md", "content": "version two"},
        "approval_id": approval_id})
    assert second.json()["status"] == "ok"
    assert stub_agent["doc.md"] == "version two"
    snapshots = [e for e in app.state.db.recent_events(20)
                 if e["event_type"] == "file_write_snapshot"]
    assert snapshots and snapshots[0]["detail"]["previous"] == "version one"


def test_files_backend_error_becomes_tool_error(client, stub_agent, monkeypatch):
    def boom(base, path):
        raise FilesBackendError("files agent unreachable: connection refused")

    monkeypatch.setattr(fc, "read_file", boom)
    r = client.post("/api/v1/tools/run", json={
        "tool": "files.read", "input": {"path": "whatever.md"}})
    body = r.json()
    assert body["status"] == "error"
    assert "unreachable" in (body["reason"] or "")


def test_files_policy_denial_when_capability_missing(settings, tmp_path, stub_agent):
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        "version: 7\ndefault_decision: deny\ncapabilities:\n"
        "  tools.list:\n    risk: low\n    decision: allow\n",
        encoding="utf-8",
    )
    settings.policy_path = policy
    from fastapi.testclient import TestClient
    from services.core.app import create_app
    client = TestClient(create_app(settings))
    r = client.post("/api/v1/tools/run", json={
        "tool": "files.read", "input": {"path": "x.md"}})
    assert r.json()["summary"] == "policy:deny"


def test_chat_second_pass_summarises_tool_result(client, stub_agent, monkeypatch):
    stub_agent["readme.md"] = "Jarvis v0.5 reads files inside allowed roots."
    calls = {"n": 0}

    async def fake(settings, system_prompt, history, user_message):
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelReply(
                text='Fetching it.\n```json\n{"action": {"tool": "files.read",'
                     ' "input": {"path": "readme.md"}}}\n```',
                model="stub", backend="stub", latency_ms=1)
        assert "Tool result:" in user_message  # the second pass sees the tool output
        return ModelReply(text="Summary: the readme describes v0.5 file access.",
                          model="stub", backend="stub", latency_ms=1)

    monkeypatch.setattr(routes_mod, "generate_reply", fake)
    r = client.post("/api/v1/chat", json={"message": "summarise readme.md"})
    body = r.json()
    assert body["action"]["status"] == "ok"
    assert "Summary: the readme describes v0.5 file access." in body["reply"]
    assert "[action] ran files.read" in body["reply"]
    assert calls["n"] == 2


def test_files_write_normalizes_model_synonyms(client, stub_agent, monkeypatch):
    """Field discovery (v0.5 beat 2.1): qwen3 proposed mode='write'. The tool
    layer forgives synonyms; the agent's strict contract never sees them."""
    seen = []

    def capture_write(base, path, content, mode="overwrite"):
        seen.append(mode)
        stub_agent[path] = content
        return {"path": path, "mode": mode, "bytes_written": len(content),
                "existed": False, "previous_bytes": 0}

    monkeypatch.setattr(fc, "write_file", capture_write)
    first = client.post("/api/v1/tools/run", json={
        "tool": "files.write",
        "input": {"path": "x.md", "content": "hi", "mode": "write"}})
    aid = first.json()["approval_id"]
    client.post(f"/api/v1/approvals/{aid}/decide", json={"approve": True})
    second = client.post("/api/v1/tools/run", json={
        "tool": "files.write",
        "input": {"path": "x.md", "content": "hi", "mode": "write"},
        "approval_id": aid})
    assert second.json()["status"] == "ok"
    assert seen == ["overwrite"]  # normalized before it ever left the core


def test_prompt_catalogue_publishes_enum_vocabulary(settings):
    from services.core.app import create_app
    app = create_app(settings)
    prompt = app.state.system_prompt
    assert "mode (one of: overwrite, append)" in prompt
