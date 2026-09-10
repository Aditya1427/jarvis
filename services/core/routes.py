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
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, File, Header, HTTPException, Query, Request, Response, UploadFile

from .db import now_utc
from .logging_setup import trace_id_ctx
from .memory import format_evidence_block, retrieve_evidence
from .model_backend import generate_reply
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
    ToolRunRequest,
    ToolRunResponse,
    ToolSpecOut,
    VoiceSpeakRequest,
)
from .tools import ToolError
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

    def _check_admin_token(state, supplied: str) -> None:
        expected = str(state.settings.admin_token).encode("utf-8")
        got = str(supplied or "").encode("utf-8")
        if not secrets.compare_digest(got, expected):
            state.db.record_event(trace_id_ctx.get(), "admin_auth_failed", {"endpoint": "kill-switch"})
            raise HTTPException(status_code=403, detail={"error": "invalid_admin_token"})

    # -- health --------------------------------------------------------------
    @router.get("/health", response_model=HealthResponse, tags=["ops"])
    async def health(request: Request) -> HealthResponse:
        st = request.app.state
        s = st.settings
        db_ok = st.db.health_check()
        halted = bool(st.kill_switch)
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
        if st.kill_switch:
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

        # 6. Persist the answer + audit event, return a typed response.
        st.db.add_message(
            trace_id, session_id, "assistant", reply.text,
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
            reply=reply.text,
            model=reply.model,
            backend=reply.backend,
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
        """Gate 1 registration → gate 2 policy → gate 3 schema → handler.
        Every branch (including refusals) lands in the audit tables."""
        st = request.app.state
        trace = trace_id_ctx.get()
        spec = st.tools.get(body.tool)

        # Gate 1: registration. Unknown names are denied, not errored: an
        # attacker probing for tools learns nothing but "no".
        if spec is None:
            try:
                st.tools.run(st, trace, body.tool, body.input, body.dry_run)
            except ToolError:
                pass
            return ToolRunResponse(
                tool=body.tool, status="denied", dry_run=body.dry_run,
                risk="unknown", capability="", summary="tool_not_registered",
                reason="tool is not in the registry; deny by default",
                trace_id=trace,
            )

        # Gate 2: policy, decided in data (policy.yaml), recorded verbatim.
        decision = st.policy.check(spec.capability)
        st.db.record_policy_decision(
            trace, spec.capability, decision.decision,
            decision.note or "tool gateway policy gate", st.policy.version,
        )
        st.db.record_event(trace, "policy_decision", {
            "capability": spec.capability, "decision": decision.decision,
            "risk": decision.risk, "via": "tool_gateway",
        })
        if decision.decision in ("block", "deny"):
            # 'confirm' is not a refusal — it is a detour through a human,
            # handled below. Only block/deny end here.
            st.db.record_tool_call(
                trace, spec.name, json.dumps(body.input, default=str),
                int(body.dry_run), "denied", f"policy:{decision.decision}",
            )
            return ToolRunResponse(
                tool=spec.name, status="denied", dry_run=body.dry_run,
                risk=decision.risk, capability=spec.capability,
                summary=f"policy:{decision.decision}", reason=decision.note,
                trace_id=trace,
            )

        # The kill switch pauses tool actions with everything else.
        if st.kill_switch:
            st.db.record_tool_call(
                trace, spec.name, json.dumps(body.input, default=str),
                int(body.dry_run), "denied", "kill_switch",
            )
            return ToolRunResponse(
                tool=spec.name, status="denied", dry_run=body.dry_run,
                risk=spec.risk, capability=spec.capability,
                summary="kill_switch",
                reason="kill switch active: tool actions are paused",
                trace_id=trace,
            )

        # Gate 2b: 'confirm' — the human gate. A confirmation-required tool
        # never runs on first contact: we file an approval request with an
        # expiry clock and return a preview. Only a retry carrying that
        # exact approval id — same tool, same inputs, unexpired, unused —
        # reaches the handler. (blueprint §4: no silent consequential
        # actions; §19: approval_requests with expires_at.)
        if decision.decision == "confirm":
            input_json = json.dumps(body.input, default=str, sort_keys=True)
            if body.dry_run:
                # Simulation stays free: previewing a consequential tool is
                # itself consequence-free.
                st.db.record_tool_call(trace, spec.name, input_json, 1, "dry_run",
                                       "preview only; handler not called")
                return ToolRunResponse(
                    tool=spec.name, status="dry_run", dry_run=True,
                    risk=spec.risk, capability=spec.capability,
                    summary="preview only; handler not called",
                    detail=spec.preview(body.input), trace_id=trace,
                )
            if not body.approval_id:
                approval_id = uuid.uuid4().hex
                expires_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=st.settings.approval_ttl_s)
                ).isoformat(timespec="seconds")
                st.db.create_approval(approval_id, trace, spec.name, input_json,
                                      spec.risk, expires_at)
                st.db.record_tool_call(trace, spec.name, input_json, 0,
                                       "confirmation_required",
                                       f"approval {approval_id} filed")
                st.db.record_event(trace, "approval_requested", {
                    "approval_id": approval_id, "tool": spec.name,
                    "risk": spec.risk, "expires_at": expires_at,
                })
                return ToolRunResponse(
                    tool=spec.name, status="confirmation_required",
                    dry_run=False, risk=spec.risk, capability=spec.capability,
                    summary="human confirmation required",
                    detail=spec.preview(body.input), reason=decision.note,
                    approval_id=approval_id, expires_at=expires_at,
                    trace_id=trace,
                )
            approval = st.db.get_approval(body.approval_id)
            refusal = None
            if approval is None:
                refusal = "approval_not_found"
            elif approval["tool_name"] != spec.name or approval["input_json"] != input_json:
                refusal = "approval_mismatch"  # no bait-and-switch on approved inputs
            elif approval["status"] in ("pending", "approved") and approval["expires_at"] <= now_utc():
                # The clock bites undecided AND approved-but-unspent requests:
                # a fresh approval means a recent one (blueprint §19 expires_at).
                st.db.set_approval_status(approval["approval_id"], "expired")
                refusal = "approval_expired"
            elif approval["status"] == "pending":
                refusal = "approval_pending"  # not decided yet: go ask the human
            elif approval["status"] == "approved":
                refusal = None  # fresh, matching, unexpired: proceed
            else:
                refusal = f"approval_{approval['status']}"  # denied | expired | consumed
            if refusal:
                st.db.record_tool_call(trace, spec.name, input_json, 0, "denied", refusal)
                return ToolRunResponse(
                    tool=spec.name, status="denied", dry_run=False,
                    risk=spec.risk, capability=spec.capability,
                    summary=refusal, reason=refusal.replace("_", " "),
                    approval_id=body.approval_id, trace_id=trace,
                )
            # Single-use: consume before running so parallel retries cannot
            # both spend the same approval.
            st.db.set_approval_status(approval["approval_id"], "consumed")
            st.db.record_event(trace, "approval_consumed",
                               {"approval_id": approval["approval_id"], "tool": spec.name})

        # Gates 3 + handler (schema errors surface as 422 with the problems).
        try:
            outcome = st.tools.run(st, trace, spec.name, body.input, body.dry_run)
        except ToolError as exc:
            if exc.kind == "schema_invalid":
                raise HTTPException(
                    status_code=422,
                    detail={"error": "schema_invalid", "problems": exc.problems},
                )
            raise
        return ToolRunResponse(
            tool=spec.name, status=outcome.status, dry_run=body.dry_run,
            risk=spec.risk, capability=spec.capability, summary=outcome.summary,
            detail=outcome.detail, reason=outcome.reason, trace_id=trace,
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
    ) -> ApprovalOut:
        """The human answers. Only a *pending* request can be decided —
        expired or already-spent approvals are immutable history."""
        st = request.app.state
        _require_policy(request, "approvals.manage")
        approval = st.db.get_approval(approval_id)
        if approval is None:
            raise HTTPException(status_code=404, detail={"error": "approval_not_found"})
        if approval["status"] != "pending":
            raise HTTPException(status_code=409, detail={
                "error": "approval_not_decidable", "status": approval["status"]})
        new_status = "approved" if body.approve else "denied"
        st.db.set_approval_status(approval_id, new_status, decided_by="ui-user")
        st.db.record_event(trace_id_ctx.get(), "approval_decided", {
            "approval_id": approval_id, "decision": new_status,
        })
        fresh = st.db.get_approval(approval_id) or {}
        return ApprovalOut(
            approval_id=approval_id, tool_name=fresh.get("tool_name", approval["tool_name"]),
            input=json.loads(approval["input_json"] or "{}"), risk=approval["risk"],
            status=new_status, requested_at=approval["requested_at"],
            expires_at=approval["expires_at"], decided_by="ui-user",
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
        st.kill_switch = bool(body.enabled)
        st.db.record_event(trace_id_ctx.get(), "kill_switch_toggled", {"enabled": st.kill_switch})
        log.warning(
            "kill switch toggled", extra={"event": "kill_switch", "detail": {"enabled": st.kill_switch}}
        )
        return {"kill_switch": st.kill_switch, "trace_id": trace_id_ctx.get()}

    return router
