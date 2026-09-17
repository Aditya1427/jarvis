"""v0.5 beat 1: the Files agent boundary — roots, resolution, refusal.

The property under test: no request, however clever, can read or write
outside JARVIS_FILES_ROOTS. Traversal, absolutes, symlink escapes and
binary reads all end in refusal; honest paths round-trip.
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from services.files.app import FileSettings, create_app


@pytest.fixture()
def agent(tmp_path):
    root = tmp_path / "Jarvis"
    root.mkdir()
    (root / "notes").mkdir()
    settings = FileSettings(roots=str(root), port=8199)
    return TestClient(create_app(settings)), root


def test_health_publishes_roots(agent):
    client, root = agent
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["roots"] == [str(root)]


def test_write_read_roundtrip(agent):
    client, root = agent
    w = client.post("/write", json={"path": "notes/hello.md", "content": "hi jarvis"})
    assert w.status_code == 200 and w.json()["bytes_written"] == 9
    r = client.get("/read", params={"path": "notes/hello.md"})
    assert r.json()["text"] == "hi jarvis" and r.json()["truncated"] is False


def test_append_mode_appends(agent):
    client, root = agent
    client.post("/write", json={"path": "log.md", "content": "one\n"})
    client.post("/write", json={"path": "log.md", "content": "two\n", "mode": "append"})
    assert (root / "log.md").read_text() == "one\ntwo\n"


def test_list_shows_written_file(agent):
    client, root = agent
    client.post("/write", json={"path": "notes/a.md", "content": "a"})
    body = client.get("/list", params={"path": "notes"}).json()
    names = [e["name"] for e in body["entries"]]
    assert "a.md" in names


def test_traversal_read_refused(agent):
    client, root = agent
    r = client.get("/read", params={"path": "../../.ssh/id_ed25519"})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "path_outside_roots"


def test_traversal_write_refused(agent):
    client, root = agent
    r = client.post("/write", json={"path": "../escape.md", "content": "nope"})
    assert r.status_code == 403
    assert not (root.parent / "escape.md").exists()


def test_absolute_path_refused(agent):
    client, root = agent
    r = client.get("/read", params={"path": "/etc/passwd"})
    assert r.status_code == 403


def test_symlink_escape_refused(agent, tmp_path):
    client, root = agent
    secret = tmp_path / "secret.txt"
    secret.write_text("outside the roots")
    link = root / "sneaky.md"
    os.symlink(secret, link)
    r = client.get("/read", params={"path": "sneaky.md"})
    assert r.status_code == 403


def test_binary_file_refused(agent):
    client, root = agent
    (root / "blob.bin").write_bytes(b"\x00\x01\x02\x03binary")
    r = client.get("/read", params={"path": "blob.bin"})
    assert r.status_code == 415


def test_missing_file_is_404(agent):
    client, root = agent
    assert client.get("/read", params={"path": "nope.md"}).status_code == 404


def test_write_leaves_no_temp_files(agent):
    """v0.5.1 H2: atomic writes must not litter — after a successful write
    the directory holds exactly what it should, no .jarvis-write-* scraps."""
    client, root = agent
    r = client.post("/write", json={"path": "clean.md", "content": "atomic"})
    assert r.status_code == 200
    assert sorted(os.listdir(root)) == ["clean.md", "notes"]


def test_failed_replace_preserves_original(agent, monkeypatch):
    """The crash-mid-write lap: if the final rename fails, the ORIGINAL file
    must survive intact and the temp file must be cleaned up."""
    client, root = agent
    (root / "orig.md").write_text("precious", encoding="utf-8")

    import services.files.app as files_app

    def boom(src, dst):
        raise OSError("disk on fire")

    monkeypatch.setattr(files_app.os, "replace", boom)
    r = client.post("/write", json={"path": "orig.md", "content": "clobber"})
    assert r.status_code == 500
    assert r.json()["detail"]["error"] == "write_failed"
    assert (root / "orig.md").read_text(encoding="utf-8") == "precious"
    assert not [p for p in os.listdir(root) if p.startswith(".jarvis-write-")]


def test_list_limit_capped_server_side(agent):
    """v0.5.1 H4 (finding #9): the listing ceiling is enforced by the server,
    not left to the caller's politeness — limit>1000 is a 422."""
    client, root = agent
    r = client.get("/list", params={"path": "", "limit": 5000})
    assert r.status_code == 422
