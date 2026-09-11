#!/usr/bin/env bash
# ============================================================================
# Jarvis Files agent — run ON THE MAC, from the repo root:
#     bash scripts/run_files.sh
#
# Serves the allowed-folder boundary (JARVIS_FILES_ROOTS, default
# ~/Documents/Jarvis) on 0.0.0.0:8101 so the Dell core can proxy tool
# calls over the tailnet. Uses the repo .venv (fastapi/uvicorn only —
# no heavy deps: a boundary keeper stays light).
# Keep this terminal tab open — the tab IS the service manager, for now.
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."

VENV="${FILES_VENV:-.venv}"
if [ ! -d "$VENV" ]; then
  echo "== creating $VENV =="
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q --upgrade pip
  "$VENV/bin/pip" install -q -r requirements.txt
fi

echo "== starting Jarvis Files agent on 0.0.0.0:8101 (roots: ${JARVIS_FILES_ROOTS:-~/Documents/Jarvis}) =="
exec "$VENV/bin/uvicorn" services.files.app:create_app --factory \
     --host 0.0.0.0 --port 8101
