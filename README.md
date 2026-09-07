# Jarvis — local-first personal AI system

A private, modular, safety-first assistant being built in public against a written
blueprint. **Current release: v0.1.0 — core text assistant service** (chat API,
sessions, notes, SQLite audit trail, deny-by-default policy, kill switch).

> Project golden rule: **one change → one test → confirm → continue.**

## The fleet

| Machine | Role | Why |
|---|---|---|
| **Dell Latitude 3340** — Ubuntu Server 26.04, `home-server`, `192.168.10.13` (DHCP-reserved) | Always-on **service host**: API, SQLite, logs, policy, audit | These services need ~200 MB RAM; reliability matters more than compute |
| **Mac** | **Dev machine + model server** (Ollama) | The Dell's i3-4005U / 3.2 GB RAM cannot run LLMs at useful speed; the model adapter lets inference live anywhere on the LAN |
| Later | Bigger inference box / GPU node behind the same adapter | Swapping brains must never mean rewriting Jarvis |

## Architecture (v0.1)

```
Browser / curl / phone (LAN)
        │  HTTP, every request tagged with X-Trace-Id
        ▼
┌──────────────────────── Dell home-server ────────────────────────┐
│  FastAPI core (services/core)                                    │
│   ├─ trace middleware ──► JSON logs (journalctl -u jarvis-core)  │
│   ├─ policy engine  ◄── policies/policy.yaml  (deny by default)  │
│   ├─ SQLite (WAL)   ◄── data/jarvis.db                           │
│   │     sessions · messages · notes · events (audit)             │
│   ├─ kill switch (admin-token protected, audited)                │
│   └─ model adapter ──────────────► mock (default)                │
│                        └────────► Ollama on the Mac (LAN)        │
└──────────────────────────────────────────────────────────────────┘
```

Design decisions and the full layer map: [`docs/architecture.md`](docs/architecture.md).

## Quickstart (any machine, 5 minutes)

```bash
git clone <your-repo-url> jarvis && cd jarvis
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env                      # defaults are safe (mock backend)
.venv/bin/pytest                          # 20+ tests, must be green
.venv/bin/uvicorn services.core.app:create_app --factory --reload --port 8000
```

Open <http://127.0.0.1:8000> — minimal chat UI. API docs at `/docs`, health at `/health`.

## Deploying to the home-server

Full runbook (network verification → SSH → bootstrap → firewall): [`docs/server-bootstrap.md`](docs/server-bootstrap.md).
Short version, on the Dell:

```bash
git clone <your-repo-url> jarvis && cd jarvis
bash scripts/check_network.sh        # finish the progress-doc verification chain
bash scripts/bootstrap_server.sh     # venv, tests, systemd unit, ufw
curl http://127.0.0.1:8000/health
```

Then from the Mac: `curl http://192.168.10.13:8000/health` and open that URL in a browser.

## Hooking up a real model (Ollama on the Mac)

1. Mac: install Ollama → `ollama pull gemma3:4b` (16 GB+) or `qwen2.5:1.5b` (8 GB).
2. Mac: serve on the LAN → `OLLAMA_HOST=0.0.0.0:11434 ollama serve` (allow the macOS firewall prompt).
3. Dell: edit `.env` → `JARVIS_MODEL_BACKEND=ollama`, `JARVIS_OLLAMA_BASE_URL=http://<mac-lan-ip>:11434`, `JARVIS_OLLAMA_MODEL=gemma3:4b`.
4. Dell: `sudo systemctl restart jarvis-core` → chat in the browser.

Record the result in a [model eval card](models/eval-card-template.md) — every model change is evidence-based.

## API surface (v0.1)

| Method & path | Purpose | Guard |
|---|---|---|
| `GET /health` | liveness, backend, uptime, kill-switch state | — |
| `POST /api/v1/chat` | send `{message, session_id?}` → reply + trace id | policy `chat.ask`, kill switch |
| `GET /api/v1/sessions/{id}/messages` | read a conversation | policy `sessions.read` |
| `POST /api/v1/notes` | save a project note `{text, tags[]}` | policy `notes.write` |
| `GET /api/v1/notes?q=` | keyword search over notes | policy `notes.read` |
| `GET /api/v1/policy` | show the live rulebook (transparency) | — |
| `POST /api/v1/admin/kill-switch` | halt/resume everything | `X-Admin-Token` + policy + audit |

## Repository layout

```
jarvis/
├── services/core/        FastAPI app: config, db, policy, model adapter, routes, UI
├── policies/policy.yaml  the rulebook — deny by default, versioned in git
├── prompts/              versioned system prompts
├── scripts/              server bootstrap, systemd unit, network pre-flight
├── tests/                pytest suite (run before every deploy)
├── docs/                 architecture, runbooks, learning log
├── models/               model eval cards (weights themselves are never committed)
├── data/ logs/ backups/  runtime state (git-ignored contents)
├── .env.example          config template (.env itself is NEVER committed)
└── CHANGELOG.md          versioned release notes
```

## Roadmap (from the master blueprint)

| Version | Scope | Status |
|---|---|---|
| **v0.1** | **Text assistant core: API, sessions, notes, audit, policy, kill switch** | **✅ built — this repo** |
| v0.2 | Voice: push-to-talk, local STT (whisper.cpp), local TTS | ⬜ |
| v0.3 | Memory/RAG: embeddings over notes, answers cite sources, delete works | ⬜ |
| v0.4 | Safe tool gateway: whitelisted tools, dry-run, confirmations | ⬜ |
| v0.5 | Laptop assistant: notes/files/tasks in allowed folders | ⬜ |
| v0.6 | Mobile companion over private network | ⬜ |
| v0.7 | Home Assistant integration, device-scoped permissions | ⬜ |
| v0.8 | Camera experiment: manual snapshots only, visible indicator | ⬜ |
| v0.9 | Always-on hardening: backups, health checks, rollback plan | ⬜ |
| v1.0 | Daily-use system with tested safety and documented ops | ⬜ |

## Safety non-negotiables (blueprint §4)

- **Deny by default** — unlisted capabilities are refused (`policies/policy.yaml`).
- **Least privilege** — the service runs under a normal user, hardened systemd unit, LAN-only firewall rule.
- **Audit everything** — every request, policy decision, model call, failure and admin action is an event row + JSON log line, correlated by trace id.
- **Human override** — token-protected kill switch halts all chat instantly (`503` while halted).
- **Secrets never in git** — `.env` is ignored; `.env.example` documents every knob.
- **No tools, no devices, no cameras in v0.1** — blocked in policy until the confirmation machinery exists.

## Development workflow

```bash
make install   # venv + deps
make test      # pytest
make lint      # ruff
make run       # uvicorn with reload
```

Keep a daily entry in [`docs/learning-log.md`](docs/learning-log.md) — the project log is part of the deliverable, not optional paperwork.
