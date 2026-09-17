#!/usr/bin/env python3
"""v0.5.1 H3 — Jarvis DB backup maker (runs on SERVER).

Daily via jarvis-backup.timer, or manually:
    .venv/bin/python scripts/backup_db.py

Doctrine: a backup you have not verified is a rumour. Every run therefore:
  1. VACUUM INTO — a consistent, compacted snapshot, safe while core is
     live (SQLite handles locking; the WAL is checkpointed into the copy).
  2. PRAGMA integrity_check ON THE FRESH COPY — if it will not open, it is
     not a backup, and the run fails loudly instead of collecting dust.
  3. A sha256 receipt + event count -> backups/latest.json (atomic swap).
  4. Retention: keep the newest KEEP snapshots.

The off-box copy is the Mac's job (scripts/backup_pull.sh) — a backup on
the same disk as the database is half a measure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB_DEFAULT = REPO / "data" / "jarvis.db"
BACKUP_DIR_DEFAULT = REPO / "backups"
KEEP = 7


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def make_backup(db_path: str, backup_dir: str, keep: int = KEEP,
                ts: str | None = None) -> dict:
    """One verified snapshot + receipt + retention. Returns the receipt."""
    os.makedirs(backup_dir, exist_ok=True)
    ts = ts or time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    out = os.path.join(backup_dir, f"jarvis-{ts}.db")
    if os.path.exists(out):
        raise RuntimeError(f"backup already exists, refusing to clobber: {out}")

    src = sqlite3.connect(db_path)
    try:
        src.execute("VACUUM INTO ?", (out,))
    finally:
        src.close()

    chk = sqlite3.connect(out)
    try:
        integrity = chk.execute("PRAGMA integrity_check").fetchone()[0]
        try:
            events = chk.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        except sqlite3.OperationalError:
            events = -1
    finally:
        chk.close()
    if integrity != "ok":
        os.unlink(out)
        raise RuntimeError(f"integrity_check failed on fresh backup: {integrity}")

    receipt = {
        "ts_utc": ts,
        "source": str(db_path),
        "file": out,
        "bytes": os.path.getsize(out),
        "sha256": sha256_file(out),
        "integrity": integrity,
        "events": events,
    }
    latest = os.path.join(backup_dir, "latest.json")
    tmp = latest + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(receipt, fh, indent=2)
    os.replace(tmp, latest)  # atomic receipt swap — the H2 habit, applied here

    snapshots = sorted(f for f in os.listdir(backup_dir)
                       if f.startswith("jarvis-") and f.endswith(".db"))
    for stale in snapshots[:-keep]:
        os.unlink(os.path.join(backup_dir, stale))
    return receipt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Jarvis DB backup maker")
    ap.add_argument("--db", default=str(DB_DEFAULT))
    ap.add_argument("--backup-dir", default=str(BACKUP_DIR_DEFAULT))
    ap.add_argument("--keep", type=int, default=KEEP)
    args = ap.parse_args(argv)
    print(json.dumps(make_backup(args.db, args.backup_dir, args.keep), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
