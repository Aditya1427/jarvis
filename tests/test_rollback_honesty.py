"""v0.5.1 H2: rollback honesty on the core side.

The doctrine under test: a snapshot you cannot fully keep is a promise you
must not make. Overwrites that would break the rollback promise are refused
BEFORE the agent is called (and before any byte changes hands); appends stay
allowed because they destroy nothing; snapshots carry SHA-256 hashes so a
restore can be verified, not hoped for.
"""
from __future__ import annotations

import hashlib

import pytest

import services.core.files_client as fc
from services.core.files_client import FilesBackendError
from services.core.tools import SNAPSHOT_CAP


@pytest.fixture()
def stub_agent(monkeypatch):
    """In-memory agent that RECORDS every write call, so refusals can be
    proven to have happened before the agent was ever touched."""
    store: dict[str, str] = {}
    calls: list[tuple] = []

    def read_file(base, path):
        if path not in store:
            raise FilesBackendError("files agent 404: not_found")
        text = store[path]
        return {"path": path, "bytes": len(text),
                "truncated": len(text) > 200000, "text": text[:200000]}

    def write_file(base, path, content, mode="overwrite"):
        calls.append((path, mode))
        existed = path in store
        previous = len(store.get(path, ""))
        store[path] = store.get(path, "") + content if mode == "append" else content
        return {"path": path, "mode": mode, "bytes_written": len(content),
                "existed": existed, "previous_bytes": previous}

    monkeypatch.setattr(fc, "read_file", read_file)
    monkeypatch.setattr(fc, "write_file", write_file)
    return store, calls


def _confirm_flow(client, tool_input):
    """The full thumb-lap: file, approve, spend with identical bytes."""
    first = client.post("/api/v1/tools/run", json={
        "tool": "files.write", "input": tool_input}).json()
    if first["status"] != "confirmation_required":
        return first
    aid = first["approval_id"]
    client.post(f"/api/v1/approvals/{aid}/decide", json={"approve": True})
    return client.post("/api/v1/tools/run", json={
        "tool": "files.write", "input": tool_input, "approval_id": aid}).json()


def test_overwrite_above_cap_refused_before_touching_agent(client, stub_agent):
    store, calls = stub_agent
    store["big.md"] = "x" * (SNAPSHOT_CAP + 1)
    body = _confirm_flow(client, {
        "path": "big.md", "content": "clobber", "mode": "overwrite"})
    assert body["status"] == "error"
    assert body["reason"] == "rollback_cap_exceeded"
    assert calls == []                                    # agent never called
    assert store["big.md"] == "x" * (SNAPSHOT_CAP + 1)    # not one byte moved


def test_append_above_cap_allowed(client, stub_agent):
    store, calls = stub_agent
    store["big.md"] = "x" * (SNAPSHOT_CAP + 1)
    body = _confirm_flow(client, {
        "path": "big.md", "content": "TAIL", "mode": "append"})
    assert body["status"] == "ok"
    assert store["big.md"].endswith("TAIL")   # append destroys nothing: allowed


def test_overwrite_of_unreadable_target_refused(client, stub_agent, monkeypatch):
    store, calls = stub_agent

    def binary_read(base, path):
        raise FilesBackendError("files agent 415: binary_file")

    monkeypatch.setattr(fc, "read_file", binary_read)
    body = _confirm_flow(client, {
        "path": "photo.bin", "content": "x", "mode": "overwrite"})
    assert body["status"] == "error"
    assert body["reason"] == "rollback_cap_exceeded"
    assert calls == []


def test_overwrite_of_missing_file_allowed(client, stub_agent):
    store, calls = stub_agent
    body = _confirm_flow(client, {
        "path": "fresh.md", "content": "hello", "mode": "overwrite"})
    assert body["status"] == "ok"
    assert calls == [("fresh.md", "overwrite")]


def test_snapshot_event_carries_hashes_and_sizes(client, app, stub_agent):
    store, calls = stub_agent
    store["doc.md"] = "version one"
    body = _confirm_flow(client, {
        "path": "doc.md", "content": "version two", "mode": "overwrite"})
    assert body["status"] == "ok"
    snaps = [e for e in app.state.db.recent_events(20)
             if e["event_type"] == "file_write_snapshot"]
    d = snaps[0]["detail"]
    assert d["previous"] == "version one"
    assert d["previous_bytes"] == 11
    assert d["previous_sha256"] == hashlib.sha256(b"version one").hexdigest()
    assert d["content_sha256"] == hashlib.sha256(b"version two").hexdigest()


def test_catalogue_publishes_the_cap(settings):
    """The model must be able to SEE the refusal rule before it proposes —
    beat 2.1's doctrine applied to the cap itself."""
    from services.core.app import create_app
    prompt = create_app(settings).state.system_prompt
    assert "over 20000" in prompt
