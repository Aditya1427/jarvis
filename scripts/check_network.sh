#!/usr/bin/env bash
# ============================================================================
# Jarvis network pre-flight — run ON THE DELL to finish the verification chain
# from the progress doc:  router -> internet IP -> DNS -> HTTPS.
#   bash scripts/check_network.sh
# Optional overrides:  GATEWAY=192.168.10.1 DNS_TARGET=pypi.org
# ============================================================================
set -u
GATEWAY="${GATEWAY:-192.168.10.1}"
DNS_TARGET="${DNS_TARGET:-pypi.org}"
PASS=0; FAIL=0

check() {
  local name="$1"; shift
  if out=$("$@" 2>&1); then
    echo "  [PASS] $name"; PASS=$((PASS+1))
  else
    echo "  [FAIL] $name"
    echo "$out" | head -n 3 | sed 's/^/         /'
    FAIL=$((FAIL+1))
  fi
}

echo "Jarvis network pre-flight ($(hostname) @ $(date -Is))"
echo
echo "[1/5] Router / gateway reachable"
check "ping $GATEWAY" bash -c "ping -c 2 -W 3 $GATEWAY >/dev/null"

echo "[2/5] Internet reachable by IP (bypasses DNS)"
check "ping 8.8.8.8" bash -c "ping -c 2 -W 3 8.8.8.8 >/dev/null"

echo "[3/5] DNS resolution works"
check "resolve $DNS_TARGET" getent hosts "$DNS_TARGET"

echo "[4/5] systemd-resolved is running (the service that does DNS)"
check "resolvectl status" bash -c "resolvectl status >/dev/null"

echo "[5/5] HTTPS outbound works (what pip/git/ollama pulls need)"
check "https://$DNS_TARGET" bash -c "curl -sI --max-time 10 https://$DNS_TARGET | head -n1 | grep -q 'HTTP/'"

echo
echo "Result: PASS=$PASS FAIL=$FAIL"
if [ "$FAIL" -eq 0 ]; then
  echo "Network verified. Next: SSH from the Mac (docs/server-bootstrap.md, Phase B)."
else
  echo "Fix the failures above before continuing — one change, one test."
  echo "Hints: [2 fail] = routing/NAT issue; [3 fail but 2 ok] = DNS config"
  echo "       (systemctl status systemd-resolved; check /etc/resolv.conf symlink);"
  echo "       [5 fail but 3 ok] = firewall or captive portal."
  exit 1
fi
