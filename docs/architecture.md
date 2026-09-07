# Jarvis architecture — v0.1 (with decision records)

Condensed from the Master Blueprint (§3 Reference Architecture) and adjusted for
the real hardware we own. Update this document whenever a layer changes.

## Layer map (blueprint → what exists today)

| Blueprint layer | v0.1 implementation | Lives where |
|---|---|---|
| Clients | Minimal web chat UI (`services/core/static/index.html`), curl, FastAPI `/docs` | any LAN browser |
| Voice pipeline | — (v0.2) | — |
| Orchestrator | `routes.py` chat flow: session → history → adapter → persist | Dell |
| Model server | Adapter: `mock` or Ollama (`model_backend.py`) | Ollama on Mac (later: anywhere) |
| Memory/RAG | SQLite notes + keyword search; vector index in v0.3 | Dell |
| Permission engine | `policy.py` + `policies/policy.yaml`, deny by default | Dell |
| Tool gateway | — (v0.4; `tools.execute` is policy-blocked today) | — |
| Audit/observability | trace ids, JSON logs, `events` table | Dell |

## Data flow of one chat request

```
POST /api/v1/chat {"message": "...", "session_id": null}
  │
  ├─ middleware: mint trace_id, set ContextVar, start timer
  ├─ kill switch check            → 503 if halted
  ├─ policy.check("chat.ask")     → 403 if not allow  (decision audited either way)
  ├─ session: validate or create  → 404 on unknown id
  ├─ persist user message         (BEFORE inference — failures stay auditable)
  ├─ load last N turns            → adapter.generate_reply(...)
  │      mock: deterministic echo │ ollama: POST /api/chat, timeout, typed errors
  ├─ persist assistant message + chat_completed event
  └─ ChatResponse {session_id, trace_id, reply, model, backend, latency_ms}
       + X-Trace-Id response header + one JSON log line
```

## Decision records (DR)

**DR-001 — The Dell hosts services, not models.**
The Latitude 3340 (i3-4005U, 2 cores @ 1.7 GHz, ~3.2 GB RAM) is below the
blueprint's Tier 0 recommendation (16 GB). Even a 1B model would crawl and would
crowd out the OS. So: Dell = always-on API/DB/audit (light, reliable); inference
runs on the most capable machine available (the Mac via Ollama) behind the
adapter. Consequence: chat requires the Mac to be awake *for now* — acceptable in
the learning phase, and exactly the seam a future GPU box or cloud fallback plugs
into without code changes.

**DR-002 — SQLite with hand-written SQL, no ORM.**
One server, one writer, tiny data. SQLAlchemy would add RAM, dependencies and
magic between us and the audit trail. Raw `sqlite3` + WAL keeps the schema
visible and matches "SQLite first; PostgreSQL later". Migration path: the schema
in `db.py` maps 1:1 to Postgres when multi-user load ever justifies it.

**DR-003 — systemd before Docker on this box.**
Docker's daemon + image layers cost hundreds of MB — real money on 3.2 GB. A
hardened systemd unit gives auto-restart, journaling and boot persistence for
~0 overhead. Docker returns in v0.9 when we containerize the *whole* service
fleet (and by then we know whether the hardware gets upgraded).

**DR-004 — Mock backend as a first-class citizen.**
The mock is not a toy: it makes the entire pipeline (policy, sessions, audit,
logging, UI) testable and demoable with zero model dependencies, and it keeps CI
green. Every feature is built against the adapter interface, so "plug in a real
brain" is configuration.

**DR-005 — Safety scaffolding ships in v0.1, not later.**
Policy file, deny-by-default, kill switch, audit events and trace ids exist from
day one because the blueprint's core lesson is that safety retrofitted onto a
working agent is how projects become dangerous. The enforcement surface grows
with capabilities; the pattern never changes.

## Security boundaries (current)

1. **Network:** server on LAN only; `ufw` allows SSH + port 8000 from
   `192.168.10.0/24` only. No public exposure. Remote access later = Tailscale
   (blueprint §9), never port forwarding.
2. **Process:** uvicorn runs as the normal user under systemd with
   `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`.
3. **Application:** admin endpoints need `X-Admin-Token` (compared with
   `secrets.compare_digest`); every decision and failure is audited.
4. **Data:** `.env` (secrets) git-ignored; DB and logs never committed; notes are
   user-created only (no automatic personal-fact memory until v0.3's consent flow).

## What changes next

- **v0.2 voice:** add `services/voice` (push-to-talk upload → whisper.cpp STT →
  core API → TTS audio back). Core API stays untouched — that's the point.
- **v0.3 memory/RAG:** add `memory_items` table + embeddings (sentence-transformers
  or Ollama embeddings), `search_memory` with source citations, delete/review UI.
- **v0.4 tools:** tool registry with typed schemas + dry-run; policy engine gains
  `confirm` decisions and `approval_requests` table.
