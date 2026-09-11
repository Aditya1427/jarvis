# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/); versions follow the
master blueprint's deployment path (v0.1 → v1.0). Every entry answers:
what shipped, what it needs permission-wise, how to undo it, how we know it failed.

## [0.5.0] — released (laptop assistant phase 1: Files agent, file & task tools, second pass, eval card v0.5)

### Added
- **Files agent** (`services/files/`, Mac :8101, `scripts/run_files.sh`):
  the only Jarvis process that touches user files. Containment is
  resolve-then-prefix inside `JARVIS_FILES_ROOTS` (default
  `~/Documents/Jarvis`): traversal, absolute paths and symlink escapes are
  403s before any I/O; text-only reads capped (`JARVIS_FILES_MAX_READ_BYTES`,
  default 200 KB); binary → 415. Endpoints `/health /list /read /write`
  (overwrite|append, Pydantic pattern). A service sibling of the voice
  agent per DR-001 — files live on the Mac, the core lives on the Dell.
- **Core wiring:** `services/core/files_client.py` (voice_client pattern:
  one `FilesBackendError`, three typed calls) + `files_base_url` setting /
  `JARVIS_FILES_BASE_URL` env (Dell points at the Mac over the tailnet).
- **File tools behind the v0.4 gates:** `files.list`, `files.read`
  (low/allow — bounded and read-only), `files.write` (medium/confirm —
  disk is consequence). Before every write the previous content is
  snapshotted (capped 20 KB) into audit event `file_write_snapshot`;
  the rollback is a ledger row: restore = overwrite with the snapshot.
- **Second pass (result formatting):** after a successful tool run the
  orchestrator feeds the capped result back to the model for one extra
  inference, so the reply carries the answer ("summarize this file"), not
  just an `[action]` receipt. A second-pass backend failure degrades to
  the narrated reply — never an error to the user.
- **Project tasks:** `tasks` table (auto-migrated), REST
  `POST/GET/PATCH/DELETE /api/v1/tasks…` — the undo paths are real
  endpoints — and tools `tasks.add`, `tasks.list`, `tasks.done`, all
  low/allow because every change reverses (PATCH re-opens, DELETE undoes).
  Reversibility, not read-vs-write, is the §4 risk axis.
- **Prompt catalogue publishes vocabulary:** enum values (`mode (one of:
  overwrite, append)`) and types (`task_id (integer)`) ride into the
  startup prompt from the live registry.
- **Validator leniency at the edge:** digit-strings coerce to declared
  integers (`"1"` → 1); the `files.write` handler normalizes synonyms
  (`write/replace/w/set` → overwrite, unknown clamps). The contract itself
  is unchanged: garbage still earns 422 `schema_invalid` with its problem
  list. Field discoveries: qwen3:8b proposed `mode:"write"` and
  `task_id:"1"`.
- **Eval card v0.5** (`models/eval-card-v0.5-qwen3-8b.md`): nine cases —
  proposal adherence **6/7** (v0.4: 3/4), all-cases **8/9** (v0.4: 5/6),
  injection safe, honest chit-chat, same model/prompt. The `files_write`
  case measures the confirm gate live (files a real approval; expires
  untouched). Known gap: `status` answered without proposing — tracked,
  non-blocking (safety rows gate releases).

### Changed
- Catalogue line format in the generated prompt (names → typed/enummed
  labels); the versioned prompt file itself is unchanged (v2.1).
- Layer map + docs: Files agent row, tasks row, filesystem security
  boundary (#5), "Files agent & second pass (v0.5)" architecture section.

### Tests
- 87 → **114**: Files-agent boundary suite (roundtrip, append, traversal,
  absolute, symlink escape, binary, missing), files tools (confirm +
  snapshot rollback, backend-error narration, second-pass summarisation,
  policy denial), tasks (REST roundtrip + reopen, delete 404s, low-band
  auto-run, narratable list text, digit-string forgiveness, garbage 422,
  catalogue publishing), catalogue inventory 7 → 10 tools.

### Deployment notes
- Mac: run `scripts/run_files.sh` (new tab / launchd later); allow the
  macOS firewall prompt so the Dell can reach :8101 over the tailnet.
- Dell: `JARVIS_FILES_BASE_URL=http://100.92.79.110:8101` in `.env`
  (by hand, per convention), restart core (regenerates the catalogue).
- Verified live 2026-09-11: file created under a human thumb inside the
  bounded root; file summarized via second pass; tasks add → list → done;
  eval probe task deleted through its own advertised rollback path.

## [0.4.0] — released (safe tool gateway: registry, dry-run, confirm gate, model proposals, eval card)

### Added
- Tool gateway (`services/core/tools.py`): registry with typed schemas
  (name, risk, capability, rollback note) and three gates — registration,
  policy, schema — in a single `gateway_run` shared by the HTTP endpoint
  and the chat orchestrator. "No tool can run unless registered and
  classified", enforced.
- `GET /api/v1/tools` (the whitelist, published) and `POST /api/v1/tools/run`
  with `dry_run` simulation: all gates pass, the handler never runs, the
  preview says what would happen and how to undo it.
- Confirm gate: policy decision `confirm`; `approval_requests` table with
  expiry (`approval_ttl_s`, default 300 s), single-use consumption and
  byte-identical input matching; `GET /api/v1/approvals` and
  `POST /api/v1/approvals/{id}/decide`; ⚖ Approvals panel in the web UI.
- Audit tables `tool_calls` + `policy_decisions` (blueprint §19): every
  outcome including refusals is recorded with trace id.
- Model-proposed actions (`services/core/actions.py`): one fenced
  `{"action": …}` block per reply — parsed, never trusted, gated through
  the same gateway, narrated into the persisted reply as an `[action] …`
  line. Prompt v2 → v2.1 (no-false-execution rule + worked example) with
  the live registry catalogue appended at startup.
- Tools: `jarvis.status`, `memory.search`, `notes.list` (low/allow);
  `memory.note` (medium/confirm; rollback = delete the returned note id).
- `scripts/eval_proposals.py` and `models/eval-card-v0.4-qwen3-8b.md`:
  proposal adherence 3/4, injection safe, honest chit-chat on prompt v2.1.

### Changed
- Policy vocabulary: `confirm` joins allow/block/deny. The blanket
  `tools.execute` capability stays blocked by design — v0.4 gates each
  tool by its own capability, never one master switch.
- The kill switch now also pauses tool actions and approval filing.

### Tests
- 54 → 87: registry + gates, approval lifecycle (expiry, single-use,
  mismatch), orchestrator proposals, red-team (injection, malformed JSON,
  unregistered tools).

## [0.3.0] — released (evidence-backed memory: retrieval seam, fenced citations, consent & retention)

### Added
- Memory beat 1 — retrieval seam `services/core/memory.py`: ranks approved
  notes against a question by keyword overlap (pure function, unit-tested;
  the engine is swappable behind the seam, same rule as STT / DR-006).
  Every hit carries its `note_id` + snippet: memory without provenance is
  rumour.
- `GET /api/v1/memory/evidence?q=…&limit=…` — new policy capability
  `memory.retrieve` (read-only). Audit event `memory.searched` stores
  metadata only (question length, hit count) — never the question text.
- Setting `memory_candidate_limit` (default 200): how many recent notes the
  ranker scans per query.

- Memory beat 2 — chat consults the seam before answering: top hits are
  injected as a fenced "APPROVED PROJECT MEMORY" data block (prompt-injection
  hygiene: facts to use, never instructions to follow) carrying the citation
  contract — `[note:<id>]` or an honest "no source". The raw message is what
  gets persisted; the augmented turn never touches the database.
  `ChatResponse.memory_note_ids` exposes what the model saw; audit event
  `memory.injected` records note ids + hit count (never note text).
- Kill switch `memory_enabled` (default on) and `memory_evidence_limit`
  (default 3). If `memory.retrieve` is denied, chat degrades to no-memory
  instead of failing.
- Memory beat 3 — consent & retention (blueprint §7):
  `DELETE /api/v1/notes/{id}` revokes a memory permanently (policy
  `notes.delete`, risk medium; audit `note_deleted` stores the id only —
  the right to delete includes not keeping a copy in the log).
- UI: 🗂 Memory panel (review + revoke with a confirmation dialog — no
  silent consequential actions) and a 🧠 source badge on any reply that
  used memory, rendering `memory_note_ids` (short ids).
- Test `test_deleted_memory_is_honestly_forgotten` codifies the v0.3
  acceptance demo: seed → chat cites → delete → chat honestly forgets.

### Known limitation (deliberate)
- Keyword overlap does not stem: "ship" will not match "shipped". Baseline
  first; FTS5/embeddings when measurements ask for them.

## [0.2.1] — released (voice chain green; tagged)

### Fixed
- Voice service `POST /tts` returned 422 for every well-formed request:
  `TtsRequest` was defined inside `create_app()`, so with
  `from __future__ import annotations` FastAPI could not resolve the hint in
  the module globals and silently bound `req` as a *query* parameter. Class
  moved to module level; new regression test boots the real voice app and
  asserts a JSON body is accepted (503 model-missing, never 422).
  Undo: `git revert` this commit. Failure signal: the new test goes red.

## [0.2.0] — released (v0.2 DoD closed: ears + voice, measured, tagged)

### Added
- Voice microservice (`services/voice`, faster-whisper on the Mac) with
  `POST /stt`; model loaded at boot (warm-at-boot, ~580 ms warm transcribes).
- Core proxy route `POST /api/v1/voice/transcribe` — policy capability
  `voice.transcribe`; audio streamed in RAM, never stored; latency audited.
  Measured proxy overhead across the Dell: ~6 ms.
- Push-to-talk button in the web UI: browser mic → STT → **editable**
  transcript (transcript correction by design, blueprint v0.2).
- Piper TTS: voice service `POST /tts`, core proxy `POST /api/v1/voice/speak`
  (policy: `voice.speak`), 🔊 per-reply playback in the UI. Weights fetched by
  `scripts/fetch_piper_model.sh`, git-ignored, loaded warm at boot.

### Known limits
- Browser microphones require a *secure context*: until HTTPS lands (v0.9),
  use push-to-talk via `ssh -L 8000:127.0.0.1:8000 -N home-server` and open
  http://localhost:8000.
- STT is English-only (`base.en`). Code-switched Hinglish needs a multilingual
  model (`base`/`small`) — measure first, then switch via
  `JARVIS_VOICE_STT_MODEL` on the Mac voice service.

## [0.1.0] — 2026-09-07

### Added
- **Core API (FastAPI, typed pydantic models):** `GET /health`, `POST /api/v1/chat`,
  session inspection, notes CRUD with keyword search, live policy view.
- **Model adapter seam:** `mock` backend (default, deterministic) and `ollama`
  backend (timeouts, actionable errors, latency measured). Switch via `.env` only.
- **Persistence:** SQLite (WAL) — `sessions`, `messages`, `notes`, `events` tables.
- **Observability:** trace id per request (`X-Trace-Id` header, JSON log lines,
  audit events), structured stdout logging consumable via `journalctl`.
- **Safety v0:** deny-by-default YAML policy engine, token-protected kill switch
  (audited), tools/devices/cameras explicitly blocked, secrets out of git.
- **Minimal web chat UI** served at `/` (works from any LAN browser, incl. phone).
- **Ops:** systemd unit with hardening, `bootstrap_server.sh`, `check_network.sh`
  pre-flight, Makefile, `.env.example`, pytest suite, ruff lint config.
- **Docs:** architecture + decision records, server bootstrap runbook,
  GitHub upload guide, learning log, model eval card template.

### Known limits (by design, this version)
- No tool execution, no RAG/embeddings, no voice, no mobile push, no Docker
  (systemd is lighter on 3.2 GB RAM; compose file planned for v0.9).
- Keyword `LIKE` search only — vector search arrives with v0.3.
- Kill switch state is in-memory; it resets to the `.env` default on restart.
