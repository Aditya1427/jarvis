#!/usr/bin/env bash
# ============================================================================
# Download a Piper TTS voice (en_US-lessac-medium, ~63 MB) into models/piper/.
# Run ON THE MAC, from the repo root:  bash scripts/fetch_piper_model.sh
#
# Weights are git-ignored on purpose (see .gitignore); what we commit is the
# eval card that records WHY this voice was chosen.
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p models/piper
BASE="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/lessac/medium"
echo "== downloading piper voice weights =="
curl -L --fail -o models/piper/en_US-lessac-medium.onnx "$BASE/en_US-lessac-medium.onnx"
curl -L --fail -o models/piper/en_US-lessac-medium.onnx.json "$BASE/en_US-lessac-medium.onnx.json"
ls -lh models/piper/
echo
echo "Done. Restart the voice service so it loads the voice at boot:"
echo "  (Ctrl+C the run_voice.sh tab, then: bash scripts/run_voice.sh)"
