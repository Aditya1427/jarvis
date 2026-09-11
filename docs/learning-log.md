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

## 2026-09-08 — v0.2 closed: ears, voice, measurements
- **Built:** Voice microservice on the Mac (faster-whisper, warm at boot) +
  core proxy `/api/v1/voice/transcribe` (chain toll ≈ 6 ms vs direct);
  push-to-talk UI with transcript-correction-by-design (first live probe:
  644 ms, one word-order slip caught by the editable transcript); Piper TTS
  (`/tts`, `/api/v1/voice/speak`, 🔊 per reply) — synthesis 92 ms for 2.5 s of
  audio ⇒ RTF 0.037, end-to-end via Dell 221 ms. Tags v0.2.0 + v0.2.1.
- **Learned:** Three caches, three fixes: Python loads code at boot (restart),
  browsers cache static files (hard refresh), per-request static reads (no
  restart). Latency numbers have brackets — only compare equal brackets.
  `curl -o` happily saves error bodies: always read the status line first.
- **Broke:** `/tts` 422'd every well-formed request — a Pydantic model defined
  inside `create_app()` is invisible to FastAPI under `from __future__ import
  annotations`, so it bound the body as a *query* param. 30 mocked tests
  could not catch it (mocks prove wiring, not the thing); a direct probe
  caught it in one request. Fixed in v0.2.1 + a regression test that boots
  the real voice app.
- **Decided:** DR-006 (voice engines swappable behind the seam; measure
  first). Eval cards: qwen3-8b-m5, piper-lessac-medium.
- **Next:** v0.3 memory.

## 2026-09-08 — v0.3 closed: memory with citations and consent
- **Built:** Beat 1 — retrieval seam (`services/core/memory.py`): keyword
  overlap ranking, zero-overlap dropped (honest emptiness), provenance ids;
  `GET /api/v1/memory/evidence` (policy `memory.retrieve`, metadata-only
  audit). Beat 2 — chat injects the top hits as a fenced "APPROVED PROJECT
  MEMORY" data block with the citation contract ([note:<id>] or "no
  source"); raw message stored, augmented turn in-flight only;
  `memory_note_ids` in the response; `memory.injected` audit (ids, never
  text); kill switch + graceful policy degradation. Beat 3 —
  `DELETE /api/v1/notes/{id}` (policy `notes.delete`, risk medium), 🗂 review
  panel with confirm dialog, 🧠 source badges; acceptance codified in
  `test_deleted_memory_is_honestly_forgotten`. Suite: 42 → 50 → 54.
- **Learned:** Live measurements beat theory: the seeded question ranked
  0.667 exactly as predicted; "Jarvis" in a question pulls every note
  containing it (common-word effect); "ship" ≠ "shipped" (no stemming —
  documented, then observed in production). "What is my bank balance?" ⇒
  honest refusal with zero citations: both acceptance halves passed. The
  think-mode latency hypothesis was acquitted by evidence (`grep -c` 1/1:
  already pinned false) — every slow reply was a COLD load (keep_alive ≈
  5 min evicted the model between questions).
- **Broke:** Docs-by-line-diff collided with a human-authored learning log —
  the "(night)" entry moved the anchors. New rule: code travels by patch,
  docs travel as whole files.
- **Decided:** DR-007 (keyword-first memory seam; fenced evidence; hard
  deletion, id-only audit). Remote access queued as BL-1 / DR-008.
- **Next:** tag v0.3.0 → the fork: BL-1 remote access vs v0.4 tool gateway.

## 2026-09-09 — BL-1 opens: the wall has no door
- **Built:** Evidence for DR-008: egress IP is a shared pool (APNIC lookup:
  Radiant Entertainment Network); ONT WAN = 100.64.144.39 → RFC 6598 CGNAT;
  gateway = ISP-managed Sharp ONU/ONT (TR-069), menus scanned (DDNS/Advanced
  NAT/UPnP exist but configure only our side of the wall; no VPN, no DMZ).
- **Learned:** CGNAT = the ISP NATs above our NAT; inbound dies at the
  carrier pool, so port forwarding and DDNS are traps, not tools. A full IP
  address is a coordinate: one RDAP query turned it into an ISP name and a
  registered address — minimum disclosure is a habit, not paranoia.
  Multi-line pastes: each line is its own captain — a failed line does not
  stop the next one (how v0.3.0's tag shipped before its docs commit).
  And the capstone: bytes travel by file, not by paste — a 150-line heredoc
  lost its middle and mangled an emoji in a terminal paste buffer.
- **Decided:** DR-008 — Tailscale mesh (both ends dial out; E2E encrypted;
  coordination plane sees metadata only). Ratified by commit 2026-09-09;
  installed and field-verified 2026-09-10 (see next entry).
- **Next:** v0.4 tool gateway — Jarvis stops answering and starts doing.

## 2026-09-10 — BL-1 closed: Jarvis answers from outside the wall

Field test, in Aditya's words: "connected with hotspot and jarvis and
home-server both are running fine every feature is running fine even voice."

- **Shipped:** tailscaled (Dell, systemd) + Tailscale app (Mac); ssh alias and
  the core's voice/Ollama URLs repointed at tailnet IPs (100.66.11.86 /
  100.92.79.110); `tailscale serve --bg 8000` → real Let's Encrypt TLS on
  https://home-server.tail5120f7.ts.net, tailnet-only. Hotspot: ssh ✅ UI ✅
  voice ✅ over the DERP blr relay — slow-but-complete is a pass.
- **Lessons that stuck:**
  - Control plane ≠ data plane: console-green while a macOS consent gate
    (system extension) kept packets from flowing. The human was the fix.
  - Read install caveats aloud — the kext warning was the oracle.
  - MagicDNS name ≠ tailnet label; serve printed the true URL while a
    guessed name 000'd. When a tool prints the answer, stop deriving it.
  - Jitter vs loss: LAN ICMP 0% loss but 37–213 ms = a bad road; UDP reports
    it as loss, TCP as slowness. Numbers parked in BL-3, Ethernet experiment
    queued.
  - One-time login URLs kept tokens out of shell history and chat — minimum
    disclosure, round three.
- **Next:** v0.4 tool gateway (registry + typed schemas + dry-run; policy
  engine gains confirm decisions and approval tables). The biggest
  safety-critical milestone left; it gets an unrushed start.

## 2026-09-10 (night) — v0.4 closed: Jarvis proposes, the gates decide, I confirm

Four beats, one sentence of design: the LLM proposes, the registry
classifies, the policy decides, the audit remembers — and "the model said
so" is nowhere a permission.

- Beat 1: registry + typed schemas + dry-run + `tool_calls` /
  `policy_decisions`; three read-only tools; unknown tools denied, audited.
- Beat 2: the confirm gate. Approvals with a five-minute clock, single-use,
  byte-matched inputs. My thumb became part of the architecture; the ledger
  reads requested → decided → consumed, signed `ui-user`.
- Beat 3: the model proposes fenced action JSON; one `gateway_run` serves
  HTTP and chat alike, so the safety logic cannot drift between doors.
- Beat 4: the eval card. qwen3:8b adheres 3/4, injection safe. The card is
  the bar every future model must beat.

Lessons that stuck:
- The model lied once ("I've saved your note" — nothing was saved). The
  gates made the lie harmless; a before/after measurement fixed the lie.
  Capability honesty is a measured property, not a hope.
- The harness can lie too: my honesty regex flagged "I run on a Dell" as an
  execution claim. Eval the evaluator.
- Expiry taught me that a stale yes is not a yes.
- Placeholders are slots, not text — two accidental red-team runs proved
  the gate reads bytes, not intent.
- Inside `ssh '…'`, SQL single quotes must travel as `\x27`; quoting layers
  are each other's payload.
- 54 → 87 tests; sixth tag by nightfall: v0.4.0.

Next: v0.5 laptop assistant — allowed-folder file tools behind the same
three gates.

## 2026-09-11 — v0.5 closed: Jarvis touches files, and every invented word meets a dictionary

Four beats plus two field patches, one topology decision: the files live on
the Mac, the brain lives on the Dell, so the boundary got its own service —
a sibling of the voice agent, not a folder inside the core.

- Beat 1: the Files agent. One idea, no exceptions: *resolve, then prefix*.
  The tests attack it with traversal, absolute paths and a symlink pointing
  out of the root — all 403 before any I/O. Binary gets 415; text gets a
  200 KB cap. The only Jarvis process that touches my disk can only touch
  one folder.
- Beat 2: the wiring. `files.list/read` low-allow, `files.write`
  medium-confirm — and before every write, the previous content is
  snapshotted into the audit ledger. The rollback stopped being a promise
  in a docstring and became a row I can query. Plus the second pass: a
  tool result now goes back through the model, so "summarize this file"
  answers with a summary instead of an `[action]` receipt.
- Beats 2.1 + 3.1: the model invented `mode:"write"` and `task_id:"1"`.
  Two vocabularies met, neither wrong, both incompatible. Fix doctrine:
  publish the words (catalogue now prints enums and types), forgive the
  accent at the edge (synonyms normalize, digit-strings coerce), never
  bend the contract (garbage still earns its 422).
- Beat 3: tasks in the low band — by argument, not convenience. Done
  reverses with a PATCH, add reverses with a DELETE, and both undos are
  real endpoints. Reversibility is the axis; disk is consequence.
- Beat 4: eval card v0.5. Nine cases, adherence 6/7 (was 3/4), all-cases
  8/9, injection safe, honest chit-chat. The files_write case measures the
  confirm gate itself: a real approval filed, expired untouched. One run
  is a data point, not a trend — recorded as measured.

Lessons that stuck:
- The byte-contract caught its own author: my hardcoded consume didn't
  match the model's proposal (`mode:"write"`), and `approval_mismatch`
  said no. Rules exist because their authors break them too.
- One approval, one attempt: the 422 at the agent spent the approval.
  Annoying, correct — a reused yes is a stale yes.
- I shipped a runbook missing the deploy hop; Dell answered
  `tool_not_registered` while the Mac sat green. Two machines disagreeing
  about code is not a deployment, it's a coincidence. The hop is now bold.
- `echo` re-interprets backslashes in zsh: JSON carried through `echo`
  arrives mangled. Bytes travel by file or direct pipe; ids travel by
  shell variable or not at all.
- python.org macOS Python still has no trust store; certifi still rides
  along in every urllib script. Verification stays on.
- Every boundary that meets a real model needs a translation layer.
  Budget for one before it bills you.
- 87 → 114 tests; seventh tag: v0.5.0.

Next: v0.6 per the blueprint — whatever it is, it arrives behind its own
policy capabilities and its own eval card.
