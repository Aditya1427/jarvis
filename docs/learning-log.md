# Learning log (living project log — blueprint §16)

Daily 10 minutes: *Today I learned / built / broke / decided / need next.*
Weekly 45 minutes: demo, failures, safety review, costs, next 3 tasks.
This file is committed — the log is part of the deliverable.

---

## Template (copy per day)

### YYYY-MM-DD
- **Built:**
- **Learned:**
- **Broke:**
- **Decided:**
- **Next:**

---

## 2026-09-07 — v0.1.0 scaffolded
- **Built:** Complete v0.1 core service: FastAPI + SQLite (WAL) + trace-id JSON
  logging + deny-by-default policy engine + audited kill switch + notes with
  keyword search + web chat UI + pytest suite + systemd/bootstrap scripts.
- **Learned:** (fill in as you work through the runbooks — Phase A→F of
  `server-bootstrap.md` is a networking + systemd + git masterclass)
- **Decided:** DR-001…DR-005 in `architecture.md` — most importantly: the Dell
  hosts services, the Mac hosts the model (3.2 GB RAM can't run LLMs usefully).
- **Next:** finish Phase A/B verification → GitHub push → deploy to Dell →
  Ollama on the Mac → first model eval card → then start v0.2 (voice).

## 2026-09-07 (evening) — server access established
- **Built:** DHCP reservation confirmed (E8:2A:EA:BE:45:5B → 192.168.10.13);
  OpenSSH server installed on the Dell; password SSH from the Mac working;
  ed25519 key pair generated on the Mac and installed via ssh-copy-id.
- **Learned:** Verified the server username CHANGED after the reinstall:
  `aditya03`, not `aditya1402` — docs updated. Lesson: documentation is a map,
  the machine is the territory; always verify identity facts after a rebuild.
  Also learned ~/.ssh/config (SSH address book) and that a wrong `User` line
  there only breaks the shortcut, not the server.
- **Broke:** ssh config first written with the old username → `ssh home-server`
  would have tried the wrong account. Fixed by editing the User line.
- **Next:** key-based login test → internet/DNS verification on the Dell →
  GitHub repo → deploy.

## 2026-09-07 (night) — network verified, Mac dev machine up
- **Built:** passwordless SSH as aditya03; Dell network layers verified (ping 0%
  loss, DNS resolves pypi + github, HTTPS 200); Mac: venv installed, make test
  19 passed, chat UI serving locally.
- **Learned:** the prompt is a seatbelt (machine + folder); layer-by-layer
  diagnosis isolates failures; Mac LAN IP is 192.168.10.23 (reserve it later);
  venv = per-project private Python.
- **Next:** first git commit, GitHub push, deploy to the Dell.
