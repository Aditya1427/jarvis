#!/bin/bash
# ============================================================================
# v0.5.1 H3 — pull the newest Dell backup OFF-BOX (runs on the MAC under
# launchd: com.jarvis.backuppull, daily 04:00 — after the Dell's 03:30 timer).
#
# A backup on the same disk as the database is half a measure. This copies
# latest.json + the snapshot it names to ~/jarvis-backups/ and VERIFIES the
# sha256 locally. Mismatch or ssh failure -> non-zero exit -> launchd logs it
# in ~/Library/Logs/jarvis-backuppull.err.log and pull-log.txt stops growing;
# (H5's jarvis.backup_status will later make "pulls stale" visible in chat).
# ============================================================================
set -euo pipefail
DEST="$HOME/jarvis-backups"
REMOTE="home-server:jarvis/backups"
mkdir -p "$DEST"

# BatchMode: fail fast on auth prompts instead of hanging a launchd job.
scp -q -o BatchMode=yes "$REMOTE/latest.json" "$DEST/latest.json"
FILE=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["file"].split("/")[-1])' "$DEST/latest.json")
SHA=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$DEST/latest.json")
scp -q -o BatchMode=yes "$REMOTE/$FILE" "$DEST/$FILE"

GOT=$(shasum -a 256 "$DEST/$FILE" | cut -d" " -f1)
if [ "$GOT" != "$SHA" ]; then
  echo "$(date -u +%FT%TZ) CHECKSUM-MISMATCH $FILE expected=$SHA got=$GOT" >> "$DEST/pull-log.txt"
  exit 1
fi
echo "$(date -u +%FT%TZ) OK $FILE $GOT" >> "$DEST/pull-log.txt"

# Retention: keep the newest 7 off-box copies too.
ls -1t "$DEST"/jarvis-*.db 2>/dev/null | tail -n +8 | xargs -I{} rm -f {} || true
