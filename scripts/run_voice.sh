#!/usr/bin/env bash
# ============================================================================
# Jarvis Voice service (STT) — run ON THE MAC, from the repo root:
#     bash scripts/run_voice.sh
#
# Reuses ~/voice-venv (created during the STT experiment), installs the
# service deps into it, and serves on 0.0.0.0:8100 so the Dell can call it.
# Keep this terminal tab open — for now the tab IS the service manager.
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."

VENV="${VOICE_VENV:-$HOME/voice-venv}"
if [ ! -d "$VENV" ]; then
  echo "== creating $VENV =="
  python3 -m venv "$VENV"
fi

echo "== installing voice deps into $VENV =="
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q -r requirements-voice.txt

echo "== starting Jarvis Voice on 0.0.0.0:8100 (model loads at boot) =="
exec "$VENV/bin/uvicorn" services.voice.app:create_app --factory \
     --host 0.0.0.0 --port 8100
