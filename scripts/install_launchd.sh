#!/usr/bin/env bash
# ============================================================================
# v0.6 beat 0 (+v0.5.1 H3) — install ALL Mac launchd jobs. Run ON THE MAC.
#   files + voice agents (KeepAlive) and the daily backup puller (calendar).
#
#   1. First stop the Terminal-tab agents (Ctrl-C in each tab) — two things
#      cannot own port 8100/8101 at once.
#   2. bash scripts/install_launchd.sh
#
# Idempotent: bootout (ignore "not loaded") then bootstrap, every run.
# Machine-specific paths are filled here, never committed (__REPO__/__HOME__).
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
U="$(id -u)"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"

for svc in files voice backuppull; do
  dst="$HOME/Library/LaunchAgents/com.jarvis.$svc.plist"
  sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" \
      "deploy/com.jarvis.$svc.plist" > "$dst"
  launchctl bootout  "gui/$U/com.jarvis.$svc" 2>/dev/null || true
  # v0.5.1 H3.1: bootout is ASYNC — bootstrapping before the old instance is
  # fully gone fails with "Bootstrap failed: 5: Input/output error". Wait for
  # the service to actually disappear (max ~5 s), then bootstrap with one retry.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "gui/$U/com.jarvis.$svc" >/dev/null 2>&1 || break
    sleep 0.5
  done
  launchctl bootstrap "gui/$U" "$dst" || { sleep 2; launchctl bootstrap "gui/$U" "$dst"; }
  echo "== bootstrapped com.jarvis.$svc =="
done

echo "== waiting for health (voice loads its model at boot; give it 30 s) =="
sleep 3
curl -s -m 5  http://127.0.0.1:8101/health || echo "(files not up yet — check ~/Library/Logs/jarvis-files.err.log)"
echo
sleep 25
curl -s -m 10 http://127.0.0.1:8100/health || echo "(voice not up yet — it may still be loading; retry: curl -s http://127.0.0.1:8100/health)"
echo
