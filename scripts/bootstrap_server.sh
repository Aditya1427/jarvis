#!/usr/bin/env bash
# ============================================================================
# Jarvis home-server bootstrap — run ON THE DELL, from the repo root:
#     cd ~/jarvis && bash scripts/bootstrap_server.sh
#
# Follows the project golden rule: one change -> one test -> confirm -> next.
# Every step prints what it did. Safe to re-run (idempotent-ish).
# ============================================================================
set -euo pipefail

REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
JARVIS_PORT="${JARVIS_PORT:-8000}"
LAN_SUBNET="${LAN_SUBNET:-192.168.10.0/24}"

cd "$REPO_DIR"
[ -f services/core/app.py ] || { echo "ERROR: run this from the root of the jarvis repo."; exit 1; }

echo "== 1/7  System updates + base packages =="
sudo apt-get update
sudo apt-get install -y python3-venv python3-pip git curl ufw

echo "== 2/7  Timezone =="
sudo timedatectl set-timezone Asia/Kolkata
timedatectl | grep -i "time zone" || true

echo "== 3/7  Python virtual environment + dependencies =="
python3 -m venv .venv
.venv/bin/pip install --upgrade pip wheel >/dev/null
.venv/bin/pip install -r requirements-dev.txt

echo "== 4/7  Runtime folders + .env =="
mkdir -p data logs backups
if [ ! -f .env ]; then
  cp .env.example .env
  echo "   Created .env from .env.example."
  echo "   !! EDIT IT NOW:  nano .env   (at minimum set JARVIS_ADMIN_TOKEN:"
  echo "      openssl rand -hex 24 )"
else
  echo "   .env already exists — leaving it untouched."
fi

echo "== 5/7  Test suite (must be green before deploying) =="
.venv/bin/pytest

echo "== 6/7  systemd service =="
sed -e "s|__USER__|$USER|g" -e "s|__REPO_DIR__|$REPO_DIR|g" scripts/jarvis-core.service \
  | sudo tee /etc/systemd/system/jarvis-core.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable jarvis-core >/dev/null 2>&1
sudo systemctl restart jarvis-core
sleep 2
systemctl is-active jarvis-core && echo "   jarvis-core is active."

echo "== 7/7  Firewall (SSH first, then Jarvis from LAN only) =="
sudo ufw allow OpenSSH >/dev/null
sudo ufw allow from "$LAN_SUBNET" to any port "$JARVIS_PORT" proto tcp >/dev/null
sudo ufw --force enable >/dev/null
sudo ufw status verbose

echo
echo "== Verify =="
curl -s "http://127.0.0.1:${JARVIS_PORT}/health" && echo
echo
echo "Bootstrap complete."
echo "  From your Mac:      curl http://192.168.10.13:${JARVIS_PORT}/health"
echo "  In Mac's browser:   http://192.168.10.13:${JARVIS_PORT}/"
echo "  Live logs:          journalctl -u jarvis-core -f"
echo "  After editing .env: sudo systemctl restart jarvis-core"
