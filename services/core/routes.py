"""HTTP routes for Jarvis Core v0.1.

Endpoint map
------------
GET  /health                             liveness + kill-switch + backend state
POST /api/v1/chat                        send a message, get a reply (sessions)
GET  /api/v1/sessions/{id}/messages      inspect a conversation
POST /api/v1/notes                       save a project note
GET  /api/v1/notes?q=...                 keyword search over notes
DELETE /api/v1/notes/{id}                revoke a memory permanently (v0.3 beat 3)
GET  /api/v1/memory/evidence?q=...       ranked notes + source ids (v0.3 memory)
GET  /api/v1/tools                       registered tool catalogue (v0.4 gateway)
POST /api/v1/tools/run                   run or dry-run a tool through all gates
GET  /api/v1/policy                      transparency: what is allowed/blocked
POST /api/v1/admin/kill-switch           token-protected halt/resume

Teaching notes
--------------
* ``_require_policy`` runs before any business logic: every capability the
  route touches must be ``allow`` in policies/policy.yaml, and the decision
  is written to the audit table either way.
* The user's message is persisted BEFORE the model is called. If inference
  fails, the audit trail still shows exactly what was asked (blueprint:
  "audit everything ... including failures").
"""
from __future__ import annotations

import json
import logging
import secrets
import time
import uuid

from fastapi import APIRouter, File, Header, HTTPException, Query, Request, Response, UploadFile

from .actions import act_on_proposal, parse_proposed_action
from .db import now_utc
from .logging_setup import trace_id_ctx
from .memory import format_evidence_block, retrieve_evidence
from .model_backend import ModelBackendError, generate_reply
from .models import (
    ApprovalDecideRequest,
    ApprovalOut,
    ChatRequest,
    ChatResponse,
    EvidenceItem,
    EvidenceResponse,
    HealthResponse,
    KillSwitchRequest,
    MessageOut,
    NoteCreate,
    NoteDeleteResponse,
    NoteOut,
    NoteSearchResponse,
    TaskCreate,
    TaskDeleteResponse,
    TaskListResponse,
    TaskOut,
    TaskStatusUpdate,
    ToolRunRequest,
    ToolRunResponse,
    ToolSpecOut,
    VoiceSpeakRequest,
)
from .tools import ToolError, gateway_run, kill_switch_engaged
from .voice_client import VoiceBackendError, speak_text, transcribe_audio

log = logging.getLogger("jarvis.routes")


def build_router() -> APIRouter:
    router = APIRouter()

    # -- helpers -----------------------------------------------------------
    def _require_policy(request: Request, capability: str) -> None:
        state = request.app.state
        decision = state.policy.check(capability)
        state.db.record_event(
            trace_id_ctx.get(),
            "policy_decision",
            {"capability": capability, "decision": decision.decision, "risk": decision.risk},
        )
        if decision.decision != "allow":
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "policy_denied",
                    "capability": capability,
                    "decision": decision.decision,
                    "note": decision.note,
                },
            )

    def _check_admin_token(state, supplied: str, endpoint: str = "kill-switch") -> None:
        expected = str(state.settings.admin_token).encode("utf-8")
        got = str(supplied or "").encode("utf-8")
        if not secrets.compare_digest(got, expected):
            state.db.record_event(trace_id_ctx.get(), "admin_auth_failed", {"endpoint": endpoint})
            raise HTTPException(status_code=403, detail={"error": "invalid_admin_token"})

    # -- health --------------------------------------------------------------
    @router.get("/health", response_model=HealthResponse, tags=["ops"])
    async def health(request: Request) -> HealthResponse:
        st = request.app.state
        s = st.settings
        db_ok = st.db.health_check()
        halted = kill_switch_engaged(st)  # v0.5.1 H1: persisted, fail-closed
        status = "halted" if halted else ("ok" if db_ok else "degraded")
        model = s.ollama_model if s.model_backend == "ollama" else "mock-echo"
        return HealthResponse(
            status=status,
            app=s.app_name,
            version=s.version,
            environment=s.environment,
            backend=s.model_backend,
            model=model,
            uptime_s=round(time.time() - st.started_at, 1),
            kill_switch=halted,
            db_ok=db_ok,
            policy_version=st.policy.version,
        )

    # -- chat ------------------------------------------------------------------
    @router.post("/api/v1/chat", response_model=ChatResponse, tags=["chat"])
    async def chat(body: ChatRequest, request: Request) -> ChatResponse:
        st = request.app.state
        trace_id = trace_id_ctx.get()

        # 1. Kill switch: the obvious software "stop everything" control.
        if kill_switch_engaged(st):  # v0.5.1 H1
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "kill_switch_active",
                    "detail": "Jarvis is halted. An admin can resume via "
                              "POST /api/v1/admin/kill-switch {\"enabled\": false}.",
                },
            )

        # 2. Policy gate (deny by default).
        _require_policy(request, "chat.ask")

        # 3. Session resolution: continue an existing one or create a new one.
        if body.session_id:
            if not st.db.session_exists(body.session_id):
                raise HTTPException(
                    status_code=404,
                    detail={"error": "unknown_session", "session_id": body.session_id},
                )
            session_id = body.session_id
        else:
            session_id = uuid.uuid4().hex
            st.db.create_session(session_id, client_info=body.client_info)
            st.db.record_event(trace_id, "session_created", {"session_id": session_id})

        # 4. Persist the user's message FIRST (audit survives model failures).
        st.db.add_message(trace_id, session_id, "user", body.message)

        # 5. Build context from prior turns and call the model adapter.
        history = st.db.get_recent_history(
            session_id, limit=st.settings.history_max_messages
        )
        # history now includes the message we just stored; drop the last entry
        # so it is passed to the adapter exactly once, as `user_message`.
        if history and history[-1] == ("user", body.message):
            history = history[:-1]

        # 5b. Memory (v0.3 beat 2): retrieve approved evidence for THIS message.
        # Degrades gracefully — kill-switched off or policy-denied means chat
        # still works, just without memory (amnesiac, not broken). The raw
        # message was persisted in step 4; the augmented turn below never
        # touches the database: evidence is derived, so it stays derivable.
        evidence: list[dict] = []
        if st.settings.memory_enabled and st.policy.check("memory.retrieve").decision == "allow":
            evidence = retrieve_evidence(
                st.db.list_notes(limit=st.settings.memory_candidate_limit),
                body.message,
                limit=st.settings.memory_evidence_limit,
            )
        block = format_evidence_block(evidence)
        user_turn = f"{body.message}\n\n{block}" if block else body.message

        reply = await generate_reply(st.settings, st.system_prompt, history, user_turn)

        # 5c. v0.4 beat 3: the model may PROPOSE one action. Proposals are
        # parsed, never trusted: they enter the same three gates as any
        # HTTP tool run (gateway_run), and the verdict is narrated into
        # the persisted reply so history shows proposal AND outcome.
        proposal = parse_proposed_action(reply.text)
        action_info: dict | None = None
        reply_text = reply.text
        if proposal is not None:
            outcome, line = act_on_proposal(st, trace_id, proposal)
            reply_text = f"{reply.text}\n\n{line}"
            action_info = {
                "tool": proposal["tool"],
                "status": outcome.status,
                "summary": outcome.summary,
                "approval_id": outcome.approval_id,
                "expires_at": outcome.expires_at,
            }
            # v0.5 beat 2 — result formatting (blueprint orchestrator row):
            # a successful tool run feeds a SECOND model pass so the reply
            # contains the answer the tool made possible ("summarise this
            # file"), not just a narration line. Capped, and a backend
            # failure here degrades to the narrated reply, never an error.
            if outcome.status == "ok" and outcome.detail:
                blob = json.dumps(outcome.detail, default=str)[:4000]
                follow_up = (
                    f"A tool you proposed just ran successfully.\n"
                    f"Tool result:\n{blob}\n\n"
                    f"Using that result, answer the user's original request "
                    f"concisely. Do not propose another action."
                )
                try:
                    second = await generate_reply(
                        st.settings, st.system_prompt, [], follow_up)
                    reply_text = f"{second.text}\n\n{line}"
                except ModelBackendError:
                    log.warning("second pass failed; keeping narrated reply",
                                extra={"event": "second_pass_failed"})

        # 6. Persist the answer + audit event, return a typed response.
        st.db.add_message(
            trace_id, session_id, "assistant", reply_text,
            model=reply.model, latency_ms=reply.latency_ms,
        )
        st.db.touch_session(session_id)
        st.db.record_event(
            trace_id,
            "chat_completed",
            {
                "session_id": session_id,
                "backend": reply.backend,
                "model": reply.model,
                "latency_ms": reply.latency_ms,
            },
        )
        if evidence:
            # Provenance audit: WHICH notes the model saw, by id — never their text.
            st.db.record_event(
                trace_id,
                "memory.injected",
                {"hits": len(evidence), "note_ids": [e["note_id"] for e in evidence]},
            )
        log.info(
            "chat completed",
            extra={
                "event": "chat_completed",
                "session_id": session_id,
                "backend": reply.backend,
                "model": reply.model,
                "latency_ms": reply.latency_ms,
            },
        )
        return ChatResponse(
            session_id=session_id,
            trace_id=trace_id,
            reply=reply_text,
            model=reply.model,
            backend=reply.backend,
            action=action_info,
            latency_ms=reply.latency_ms,
            created_at=now_utc(),
            memory_note_ids=[e["note_id"] for e in evidence],
        )

    @router.get(
        "/api/v1/sessions/{session_id}/messages",
        response_model=list[MessageOut],
        tags=["chat"],
    )
    async def session_messages(session_id: str, request: Request) -> list[MessageOut]:
        st = request.app.state
        _require_policy(request, "sessions.read")
        if not st.db.session_exists(session_id):
            raise HTTPException(status_code=404, detail={"error": "unknown_session"})
        return [MessageOut(**m) for m in st.db.get_messages(session_id)]

    # -- notes -------------------------------------------------------------------
    @router.post("/api/v1/notes", response_model=NoteOut, status_code=201, tags=["notes"])
    async def create_note(body: NoteCreate, request: Request) -> NoteOut:
        st = request.app.state
        _require_policy(request, "notes.write")
        note_id = uuid.uuid4().hex
        text = body.text.strip()
        st.db.create_note(note_id, text, ",".join(body.tags), source="api")
        st.db.record_event(trace_id_ctx.get(), "note_created", {"note_id": note_id, "tags": body.tags})
        note = st.db.get_note(note_id)
        if note is None:  # should be impossible; fail loudly rather than fake data
            raise HTTPException(status_code=500, detail={"error": "note_persist_failed"})
        return NoteOut(**note)

    @router.get("/api/v1/notes", response_model=NoteSearchResponse, tags=["notes"])
    async def search_notes(
        request: Request,
        q: str = Query(default="", max_length=200),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> NoteSearchResponse:
        st = request.app.state
        _require_policy(request, "notes.read")
        query = q.strip()
        rows = st.db.search_notes(query, limit) if query else st.db.list_notes(limit)
        return NoteSearchResponse(query=query, count=len(rows), notes=[NoteOut(**n) for n in rows])

    @router.delete("/api/v1/notes/{note_id}", response_model=NoteDeleteResponse, tags=["notes"])
    async def delete_note(note_id: str, request: Request) -> NoteDeleteResponse:
        """Revoke one memory, permanently (blueprint §7: consent & retention).

        The audit event stores the note id only — the right to delete a
        memory includes not keeping a copy of it in the log.
        """
        st = request.app.state
        _require_policy(request, "notes.delete")
        if not st.db.delete_note(note_id):
            raise HTTPException(
                status_code=404, detail={"error": "unknown_note", "note_id": note_id}
            )
        st.db.record_event(trace_id_ctx.get(), "note_deleted", {"note_id": note_id})
        return NoteDeleteResponse(note_id=note_id, deleted=True)

    # -- v0.5 beat 3: project tasks -------------------------------------------
    @router.post("/api/v1/tasks", response_model=TaskOut, status_code=201, tags=["tasks"])
    async def create_task(body: TaskCreate, request: Request) -> TaskOut:
        st = request.app.state
        _require_policy(request, "tasks.write")
        # v0.5.1 H4 (finding #9): an unbounded open list is a slow leak.
        open_rows = st.db.list_tasks(status="open", limit=st.settings.max_open_tasks)
        if len(open_rows) >= st.settings.max_open_tasks:
            raise HTTPException(status_code=409, detail={
                "error": "too_many_open_tasks", "max": st.settings.max_open_tasks})
        task = st.db.add_task(body.text.strip())
        st.db.record_event(trace_id_ctx.get(), "task_created",
                           {"task_id": task["task_id"]})
        return TaskOut(**task)

    @router.get("/api/v1/tasks", response_model=TaskListResponse, tags=["tasks"])
    async def list_tasks(
        request: Request,
        status: str = Query(default="", pattern="^(|open|done)$"),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> TaskListResponse:
        st = request.app.state
        _require_policy(request, "tasks.read")
        rows = st.db.list_tasks(status or None, limit)
        return TaskListResponse(count=len(rows), tasks=[TaskOut(**t) for t in rows])

    @router.patch("/api/v1/tasks/{task_id}", response_model=TaskOut, tags=["tasks"])
    async def update_task_status(
        task_id: int, body: TaskStatusUpdate, request: Request
    ) -> TaskOut:
        st = request.app.state
        _require_policy(request, "tasks.write")
        task = st.db.set_task_status(task_id, body.status)
        if task is None:
            raise HTTPException(
                status_code=404, detail={"error": "unknown_task", "task_id": task_id})
        st.db.record_event(trace_id_ctx.get(), "task_status",
                           {"task_id": task_id, "status": body.status})
        return TaskOut(**task)

    @router.delete("/api/v1/tasks/{task_id}", response_model=TaskDeleteResponse, tags=["tasks"])
    async def delete_task(task_id: int, request: Request) -> TaskDeleteResponse:
        """The undo path for tasks.add — reversible by design (blueprint §4)."""
        st = request.app.state
        _require_policy(request, "tasks.delete")
        if not st.db.delete_task(task_id):
            raise HTTPException(
                status_code=404, detail={"error": "unknown_task", "task_id": task_id})
        st.db.record_event(trace_id_ctx.get(), "task_deleted", {"task_id": task_id})
        return TaskDeleteResponse(task_id=task_id, deleted=True)

    # -- memory (v0.3, beat 1): ranked evidence for a question ----------------
    @router.get("/api/v1/memory/evidence", response_model=EvidenceResponse, tags=["memory"])
    async def memory_evidence(
        request: Request,
        q: str = Query(min_length=1, max_length=500, description="The question to find sources for."),
        limit: int = Query(default=3, ge=1, le=10, description="Max evidence items."),
    ) -> EvidenceResponse:
        """Rank approved notes against a question; every hit carries its id.

        Read-only. The audit event stores metadata only (question length,
        hit count) — the question itself is user data, and user data does
        not get copied into a second table just because we logged a call.
        """
        st = request.app.state
        trace_id = trace_id_ctx.get()
        _require_policy(request, "memory.retrieve")
        candidates = st.db.list_notes(limit=st.settings.memory_candidate_limit)
        evidence = retrieve_evidence(candidates, q, limit=limit)
        st.db.record_event(
            trace_id, "memory.searched",
            {"q_chars": len(q), "hits": len(evidence), "limit": limit},
        )
        return EvidenceResponse(
            question=q, count=len(evidence), evidence=[EvidenceItem(**e) for e in evidence]
        )

    # -- voice (v0.2): push-to-talk transcription proxy -------------------------
    @router.post("/api/v1/voice/transcribe", tags=["voice"])
    async def voice_transcribe(request: Request, audio: UploadFile = File(...)) -> dict:
        """Accept audio from a client, transcribe it on the Mac voice service.

        Audio is streamed straight through: never written to disk, never
        stored in the database (see policy.yaml voice.transcribe). Only the
        transcript length, language and latency land in the audit trail.
        """
        st = request.app.state
        trace_id = trace_id_ctx.get()
        _require_policy(request, "voice.transcribe")
        data = await audio.read()
        if not data:
            raise HTTPException(status_code=422, detail={"error": "empty_audio"})
        # v0.5.1 H4 (finding #9): cap the upload before it can exhaust the box.
        if len(data) > st.settings.max_audio_bytes:
            raise HTTPException(status_code=413, detail={
                "error": "audio_too_large",
                "max_bytes": st.settings.max_audio_bytes})
        try:
            result = await transcribe_audio(
                st.settings,
                data,
                audio.filename or "audio.webm",
                audio.content_type or "application/octet-stream",
            )
        except VoiceBackendError as exc:
            st.db.record_event(trace_id, "voice.failed", {"detail": str(exc)})
            raise HTTPException(
                status_code=502,
                detail={
                    "error": "voice_backend_unavailable",
                    "detail": str(exc),
                    "trace_id": trace_id,
                },
            ) from exc
        st.db.record_event(
            trace_id,
            "voice.transcribed",
            {
                "latency_ms": result.get("latency_ms"),
                "chars": len(result.get("text", "")),
                "language": result.get("language"),
            },
        )
        return result

    @router.post("/api/v1/voice/speak", tags=["voice"])
    async def voice_speak(request: Request, body: VoiceSpeakRequest) -> Response:
        """Synthesize speech on the Mac voice service and stream the WAV back.

        Audio is generated on demand and streamed; nothing is stored.
        """
        st = request.app.state
        trace_id = trace_id_ctx.get()
        _require_policy(request, "voice.speak")
        try:
            audio = await speak_text(st.settings, body.text)
        except VoiceBackendError as exc:
            st.db.record_event(trace_id, "voice.failed", {"kind": "tts", "detail": str(exc)})
            raise HTTPException(
                status_code=502,
                detail={
                    "error": "voice_backend_unavailable",
                    "detail": str(exc),
                    "trace_id": trace_id,
                },
            ) from exc
        st.db.record_event(
            trace_id, "voice.spoke", {"chars": len(body.text), "bytes": len(audio)}
        )
        return Response(content=audio, media_type="audio/wav")

    # -- policy transparency ---------------------------------------------------------
    # -- v0.4 tool gateway -----------------------------------------------------
    @router.get("/api/v1/tools", response_model=list[ToolSpecOut], tags=["tools"])
    async def list_tools(request: Request) -> list[ToolSpecOut]:
        """The registered whitelist, published: safety must be visible."""
        _require_policy(request, "tools.list")
        return [
            ToolSpecOut(
                name=s.name,
                description=s.description,
                capability=s.capability,
                risk=s.risk,
                input_schema=s.input_schema,
                rollback=s.rollback,
            )
            for s in request.app.state.tools.list()
        ]

    @router.post("/api/v1/tools/run", response_model=ToolRunResponse, tags=["tools"])
    async def run_tool(body: ToolRunRequest, request: Request) -> ToolRunResponse:
        """Thin HTTP shell over gateway_run: the gates live in tools.py so
        the chat orchestrator and this endpoint can never drift apart."""
        st = request.app.state
        trace = trace_id_ctx.get()
        outcome = gateway_run(st, trace, body.tool, body.input, body.dry_run, body.approval_id)
        if outcome.status == "denied" and outcome.summary == "schema_invalid":
            raise HTTPException(
                status_code=422,
                detail={"error": "schema_invalid", "problems": outcome.problems},
            )
        return ToolRunResponse(
            tool=body.tool, status=outcome.status, dry_run=body.dry_run,
            risk=outcome.risk, capability=outcome.capability, summary=outcome.summary,
            detail=outcome.detail, reason=outcome.reason,
            approval_id=outcome.approval_id, expires_at=outcome.expires_at,
            trace_id=trace,
        )

    # -- v0.4 approvals: the human confirmation surface -------------------------
    @router.get("/api/v1/approvals", response_model=list[ApprovalOut], tags=["safety"])
    async def list_approvals(request: Request, status: str | None = Query(default=None)) -> list[ApprovalOut]:
        """Pending confirmations, visible: the dashboard's to-sign queue."""
        _require_policy(request, "approvals.manage")
        rows = request.app.state.db.list_approvals(status=status)
        return [
            ApprovalOut(
                approval_id=r["approval_id"], tool_name=r["tool_name"],
                input=json.loads(r["input_json"] or "{}"), risk=r["risk"],
                status=r["status"], requested_at=r["requested_at"],
                expires_at=r["expires_at"], decided_by=r["decided_by"],
            )
            for r in rows
        ]

    @router.post("/api/v1/approvals/{approval_id}/decide", response_model=ApprovalOut, tags=["safety"])
    async def decide_approval(
        approval_id: str, body: ApprovalDecideRequest, request: Request,
        x_admin_token: str = Header(default=""),
    ) -> ApprovalOut:
        """The human answers. Only a *pending* request can be decided —
        expired or already-spent approvals are immutable history."""
        st = request.app.state
        # v0.5.1 H4 (review finding #3): the thumb now carries identity.
        # Anyone on the tailnet could decide before; only the admin-token
        # holder can now — and the row records who decided, not "ui-user".
        _check_admin_token(st, x_admin_token, endpoint="approval-decide")
        _require_policy(request, "approvals.manage")
        approval = st.db.get_approval(approval_id)
        if approval is None:
            raise HTTPException(status_code=404, detail={"error": "approval_not_found"})
        if approval["status"] != "pending":
            raise HTTPException(status_code=409, detail={
                "error": "approval_not_decidable", "status": approval["status"]})
        new_status = "approved" if body.approve else "denied"
        st.db.set_approval_status(approval_id, new_status, decided_by="admin-token")
        st.db.record_event(trace_id_ctx.get(), "approval_decided", {
            "approval_id": approval_id, "decision": new_status,
        })
        fresh = st.db.get_approval(approval_id) or {}
        return ApprovalOut(
            approval_id=approval_id, tool_name=fresh.get("tool_name", approval["tool_name"]),
            input=json.loads(approval["input_json"] or "{}"), risk=approval["risk"],
            status=new_status, requested_at=approval["requested_at"],
            expires_at=approval["expires_at"], decided_by="admin-token",
        )

    @router.get("/api/v1/policy", tags=["safety"])
    async def get_policy(request: Request) -> dict:
        """Show the live policy. Safety must be visible, not hidden."""
        return request.app.state.policy.as_dict()

    # -- admin: kill switch -----------------------------------------------------------------
    @router.post("/api/v1/admin/kill-switch", tags=["safety"])
    async def set_kill_switch(
        body: KillSwitchRequest,
        request: Request,
        x_admin_token: str = Header(default=""),
    ) -> dict:
        st = request.app.state
        _check_admin_token(st, x_admin_token)
        _require_policy(request, "admin.kill_switch")
        engage = bool(body.enabled)
        # v0.5.1 H1: persist FIRST — the DB is the truth across restarts.
        # Engaging always takes effect (the fail-safe direction); RESUMING
        # requires a successful persist, so a restart can never silently
        # re-arm tools after an incident.
        persisted = True
        try:
            st.db.set_state("kill_switch_paused", "1" if engage else "0")
        except Exception:
            persisted = False
        if engage or persisted:
            st.kill_switch = engage
        try:
            st.db.record_event(trace_id_ctx.get(), "kill_switch_toggled",
                               {"enabled": engage, "persisted": persisted})
        except Exception:
            log.warning("kill-switch toggle audit write failed",
                        extra={"event": "audit_write_failed"})
        if not persisted:
            raise HTTPException(status_code=500, detail={
                "error": "state_persist_failed", "kill_switch": st.kill_switch})
        log.warning(
            "kill switch toggled", extra={"event": "kill_switch", "detail": {"enabled": engage}}
        )
        return {"kill_switch": st.kill_switch, "persisted": True,
                "trace_id": trace_id_ctx.get()}

    return router
