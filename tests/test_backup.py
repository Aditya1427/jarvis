"""v0.5.1 H3: the backup maker — a backup you have not verified is a rumour.

These tests hold scripts/backup_db.py to its doctrine: the snapshot must be a
real, openable database carrying the live data; the receipt's sha256 must
match the bytes on disk; latest.json must point at the newest run; retention
must keep exactly the newest KEEP; and an existing snapshot is never
clobbered.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from services.core.db import Database

_spec = importlib.util.spec_from_file_location(
    "backup_db", Path(__file__).resolve().parent.parent / "scripts" / "backup_db.py")
bk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bk)


@pytest.fixture()
def live_db(tmp_path):
    db = Database(tmp_path / "jarvis.db")
    db.init_schema()
    for i in range(3):
        db.record_event(None, f"test_event_{i}", {"i": i})
    return db, tmp_path / "backups"


def test_backup_is_a_real_db_with_receipt_sha_matching(live_db):
    db, bdir = live_db
    r = bk.make_backup(str(db.path), str(bdir), ts="20260917-000001")
    assert r["integrity"] == "ok"
    assert r["events"] == 3
    out = Path(r["file"])
    assert out.exists() and r["bytes"] == out.stat().st_size
    # the receipt's promise matches the actual bytes on disk
    assert r["sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    # and the copy is a standalone database carrying the live data
    conn = sqlite3.connect(str(out))
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3
    conn.close()


def test_latest_receipt_points_at_newest(live_db):
    db, bdir = live_db
    bk.make_backup(str(db.path), str(bdir), ts="20260917-000001")
    r2 = bk.make_backup(str(db.path), str(bdir), ts="20260917-000002")
    latest = json.loads((bdir / "latest.json").read_text(encoding="utf-8"))
    assert latest["file"] == r2["file"]
    assert latest["sha256"] == r2["sha256"]


def test_retention_keeps_newest_seven(live_db):
    db, bdir = live_db
    for i in range(9):
        bk.make_backup(str(db.path), str(bdir), ts=f"20260917-00000{i}")
    kept = sorted(p.name for p in bdir.glob("jarvis-*.db"))
    assert len(kept) == 7
    assert kept[0] == "jarvis-20260917-000002.db"   # oldest two pruned
    assert kept[-1] == "jarvis-20260917-000008.db"  # newest kept


def test_backup_refuses_to_clobber_existing_snapshot(live_db):
    db, bdir = live_db
    bk.make_backup(str(db.path), str(bdir), ts="20260917-000001")
    with pytest.raises(RuntimeError, match="refusing to clobber"):
        bk.make_backup(str(db.path), str(bdir), ts="20260917-000001")
