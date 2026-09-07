# Home-server bootstrap runbook (Dell Latitude 3340 → Jarvis host)

Continues exactly where the *Progress & Troubleshooting Summary* stopped.
Verified so far: Wi-Fi `wlp3s0` UP, reserved IP `192.168.10.13`, gateway
`192.168.10.1`, router ping OK.

> **Golden rule: one change → one test → confirm → continue.**
> Do the phases in order. Do not skip a failing check — fix it first.
> Server username verified after the clean reinstall: `aditya03`
> (the old install used `aditya1402` — the progress doc warned to re-verify, and it did change).

---

## Phase A — finish network verification (on the Dell, physically or via console)

Run the pre-flight script (it's in this repo; if you don't have the repo on the
Dell yet, run the commands manually — they're printed inside the script):

```bash
bash scripts/check_network.sh
```

Manual equivalent, one test at a time:

| # | Test | Command | Pass looks like |
|---|---|---|---|
| 1 | Router | `ping -c 3 192.168.10.1` | `0% packet loss` |
| 2 | Internet by IP | `ping -c 3 8.8.8.8` | `0% packet loss` |
| 3 | DNS resolution | `getent hosts pypi.org` | prints IP addresses |
| 4 | DNS service | `resolvectl status \| head -n 20` | shows DNS servers on `wlp3s0` |
| 5 | HTTPS out | `curl -sI https://pypi.org \| head -n 1` | `HTTP/2 200` |

**If test 2 fails but 1 passes:** routing/NAT problem — re-check
`ip -4 route` shows `default via 192.168.10.1 dev wlp3s0`.
**If test 3 fails but 2 passes (the exact failure from the old install):**
DNS is broken, not the network. Check:

```bash
systemctl is-active systemd-resolved        # must be active
ls -l /etc/resolv.conf                      # should symlink into /run/systemd/resolve/
sudo systemctl enable --now systemd-resolved
```

Do not hand-edit `/etc/resolv.conf` and do not touch files under `/run` —
those were the traps last time.

## Phase B — SSH from the Mac (once, then it's forever easy)

On the **Mac**:

```bash
# 1. Key pair (skip if ~/.ssh/id_ed25519 already exists)
ls ~/.ssh/id_ed25519.pub 2>/dev/null || ssh-keygen -t ed25519 -C "aditya@mac"

# 2. Copy your public key to the Dell (asks for the Dell password once)
ssh-copy-id aditya03@192.168.10.13

# 3. Friendly alias so you never type the IP again
cat >> ~/.ssh/config <<'EOF'
Host home-server
    HostName 192.168.10.13
    User aditya03
    IdentityFile ~/.ssh/id_ed25519
EOF

# 4. Test — must log in WITHOUT asking for a password
ssh home-server 'hostname && whoami && uptime'
```

Expected: `home-server`, your username, an uptime line.
**If "Host is down":** the Dell's IP changed or Wi-Fi dropped — check the router's
client list; the DHCP reservation should keep it at `.13`.

## Phase C — get the code onto the Dell

Preferred (after the GitHub push — see `docs/github-upload.md`):

```bash
ssh home-server
git clone https://github.com/YOUR_USERNAME/jarvis.git ~/jarvis
```

Alternative (before GitHub exists): from the Mac,
`scp jarvis-v0.1.zip home-server:~/`, then on the Dell:
`sudo apt-get install -y unzip && unzip ~/jarvis-v0.1.zip -d ~ && cd ~/jarvis`.

## Phase D — bootstrap the server

```bash
cd ~/jarvis
bash scripts/check_network.sh        # re-verify (should be all PASS)
bash scripts/bootstrap_server.sh     # updates, venv, tests, systemd, firewall
nano .env                            # set a real JARVIS_ADMIN_TOKEN:
                                     #   openssl rand -hex 24
sudo systemctl restart jarvis-core
```

The script installs a hardened systemd unit (`jarvis-core.service`) that:
starts at boot, restarts on crash, reads `.env`, logs JSON to the journal,
and binds port 8000. The firewall (`ufw`) allows SSH + port 8000 **from the
LAN subnet only** — nothing is reachable from the internet.

## Phase E — verify end-to-end

```bash
# on the Dell
curl -s http://127.0.0.1:8000/health
journalctl -u jarvis-core -n 20      # startup + request JSON logs

# on the Mac
curl -s http://192.168.10.13:8000/health
curl -s -X POST http://192.168.10.13:8000/api/v1/chat \
     -H 'Content-Type: application/json' \
     -d '{"message":"Jarvis, report for duty"}'
# then open http://192.168.10.13:8000 in the Mac's browser → chat UI
```

**Pass criteria:** health says `"status":"ok"`, chat returns a `trace_id` and a
reply, and the same trace id appears in `journalctl -u jarvis-core -f`.

## Phase F — give Jarvis a real brain (Ollama on the Mac)

```bash
# Mac (one-time): install Ollama — https://ollama.com/download (or: brew install ollama)
ollama pull gemma3:4b            # 16 GB+ Mac; use qwen2.5:1.5b on 8 GB
OLLAMA_HOST=0.0.0.0:11434 ollama serve   # accept LAN connections (allow firewall prompt)
ipconfig getifaddr en0           # note the Mac's LAN IP, e.g. 192.168.10.7
```

```bash
# Dell: point the adapter at the Mac
ssh home-server
nano ~/jarvis/.env
#   JARVIS_MODEL_BACKEND=ollama
#   JARVIS_OLLAMA_BASE_URL=http://192.168.10.7:11434   <-- your Mac's IP
#   JARVIS_OLLAMA_MODEL=gemma3:4b
sudo systemctl restart jarvis-core
curl -s http://127.0.0.1:8000/health    # backend should now say "ollama"
```

Test chat in the browser. First reply is slow (model load); later replies much
faster. Write down speed/quality in `models/` using the eval card template —
model decisions in this project are evidence-based.

**Tip:** give the Mac a DHCP reservation too (same router page you used for the
Dell), so its IP never changes.

## Troubleshooting table

| Symptom | First check | Likely cause |
|---|---|---|
| `curl` from Mac: connection refused | `systemctl status jarvis-core` on Dell | service down, or ufw rule missing |
| Health OK but chat → 502 | `journalctl -u jarvis-core -n 50` | Ollama unreachable: URL wrong, Mac asleep, `ollama serve` not LAN-bound, macOS firewall |
| Chat → 503 | health `kill_switch` field | kill switch is on (resume via admin endpoint) |
| Everything slow on first message | — | normal: Ollama loads the model into RAM on first use |
| `ssh: Host is down` | ping `192.168.10.13` | Dell Wi-Fi dropped / IP changed |
| Tests fail during bootstrap | read the pytest output | don't deploy red — fix or ask |

## Weekly ops habit (blueprint §20)

- `sudo apt update && sudo apt upgrade -y` (then `sudo systemctl restart jarvis-core` if Python packages changed)
- Review failures: `journalctl -u jarvis-core --since "7 days ago" | grep -i error`
- Backup: `sqlite3 data/jarvis.db ".backup backups/jarvis-$(date +%F).db"` + copy `policies/`, `.env` (encrypted), `prompts/`
- Remove permissions you no longer use from `policy.yaml`.
