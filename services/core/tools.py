"""Jarvis Tool Gateway — registry, typed schemas, dry-run (blueprint v0.4).

The blueprint's acceptance line for this module is our constitution:
    "No tool can run unless registered and classified."

Design notes (teaching)
-----------------------
* A tool is *data first, code second*: a ``ToolSpec`` carries the name,
  risk level, policy capability, a JSON-schema-subset input contract and
  a rollback note. The handler is just a callable plugged into that
  contract — swapping a tool's implementation never touches the gateway.
* Three gates stand between a request and a handler, in this order:
  1. **registration** — an unknown tool name is denied and audited
     (deny by default, blueprint §4);
  2. **policy** — the tool's capability must be ``allow`` in
     policies/policy.yaml; the decision is written to
     ``policy_decisions`` (route layer, blueprint §19);
  3. **schema** — inputs are validated against the declared contract;
     malformed input is a 422, never a surprise inside a handler.
* ``dry_run`` passes every gate but stops *before* the handler and
  returns exactly what would have happened, including the rollback
  note (blueprint §12: "simulation mode for every tool before real
  execution").
* Beat 1 ships read-only tools only. Consequential tools arrive with
  the confirmation flow (beat 2) — the risk level is what will route
  them into "ask every time".
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .db import now_utc
from . import files_client
from .files_client import FilesBackendError
from .logging_setup import trace_id_ctx

log = logging.getLogger("jarvis.tools")

# JSON-schema-subset types we enforce. Deliberately tiny: a schema you
# can audit by eye beats a schema language nobody reads.
_SCHEMA_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


class ToolError(Exception):
    """The gateway refusing a call: unknown tool, bad input, duplicate spec."""

    def __init__(self, kind: str, problems: list[str] | None = None):
        super().__init__(kind)
        self.kind = kind
        self.problems = problems or []


@dataclass(frozen=True)
class ToolSpec:
    """One registered tool: contract + capability + rollback + handler."""

    name: str
    description: str
    capability: str  # policy capability id that governs this tool
    risk: str  # low | medium | high | critical (mirrors policy.yaml)
    input_schema: dict  # {"properties": {...}, "required": [...]}
    rollback: str  # the blueprint question: "how do I undo it?"
    handler: Callable[[Any, dict], dict]  # handler(state, validated_input)

    def preview(self, params: dict) -> dict:
        """The dry-run contract: what would run, with what, undo-how."""
        return {
            "tool": self.name,
            "would_run_with": params,
            "rollback": self.rollback,
        }


@dataclass
class ToolOutcome:
    """Result of a gateway run that reached (or deliberately stopped
    before) the handler. Policy/registration denials are handled by the
    route layer so they can carry the policy decision verbatim."""

    status: str  # ok | dry_run | error
    summary: str
    detail: dict | None = None
    reason: str | None = None


# v0.5.1 H2: the rollback snapshot cap, in characters. An overwrite whose
# previous content cannot be fully snapshotted is refused up front — the
# rollback promise never silently breaks.
SNAPSHOT_CAP = 20000


def kill_switch_engaged(state: Any) -> bool:
    """v0.5.1 H1: the persisted switch is the truth, and ANY read failure
    means HALTED (fail-closed). The .env default only seeds a virgin DB."""
    try:
        persisted = state.db.get_kill_switch()
    except Exception:
        return True
    if persisted is not None:
        return persisted
    return bool(getattr(state, "kill_switch", True))


def validate_input(spec: ToolSpec, params: dict) -> dict:
    """Enforce the declared contract: required keys present, declared
    types honoured, unknown keys refused (typos must not slip through
    into a handler)."""
    schema = spec.input_schema or {}
    props = schema.get("properties", {})
    required = schema.get("required", [])
    problems = [f"missing required input '{k}'" for k in required if k not in params]
    for key, value in params.items():
        decl = props.get(key)
        if decl is None:
            problems.append(f"unknown input '{key}'")
            continue
        declared = str(decl.get("type", "string"))
        # v0.5 beat 3.1: forgive surface noise — the model narrates chat, and
        # chat speaks in text, so "1" arrives where an integer was declared.
        # Digit-strings coerce; everything else stays strict ("abc", "1.5"
        # still fail). Field discovery: tasks.done got task_id="1".
        if declared == "integer" and isinstance(value, str):
            candidate = value.strip()
            if candidate.lstrip("-").isdigit():
                value = int(candidate)
                params[key] = value
        expected = _SCHEMA_TYPES.get(declared)
        if expected is not None and not isinstance(value, expected):
            problems.append(f"input '{key}' must be of type {declared}")
        elif declared in ("integer", "number") and isinstance(value, bool):
            # Python quirk: isinstance(True, int) is True. JSON true is
            # not a number; refuse it explicitly.
            problems.append(f"input '{key}' must be of type {decl.get('type')}")
    if problems:
        raise ToolError("schema_invalid", problems)
    return params


@dataclass
class ToolRegistry:
    """The whitelist. Everything not in here does not exist."""

    specs: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self.specs:
            raise ToolError("duplicate_tool", [spec.name])
        self.specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self.specs.get(name)

    def list(self) -> list[ToolSpec]:
        return [self.specs[name] for name in sorted(self.specs)]

    def run(
        self,
        state: Any,
        trace_id: str | None,
        name: str,
        params: dict,
        dry_run: bool,
    ) -> ToolOutcome:
        """Gates 1 + 3 and the handler call; gate 2 (policy) lives in the
        route so the HTTP layer can return the decision verbatim. Every
        terminal outcome is written to ``tool_calls`` (blueprint §19)."""
        spec = self.get(name)
        if spec is None:
            self._record(state, trace_id, name, params, dry_run, "denied", "tool_not_registered")
            raise ToolError("tool_not_registered", [name])
        try:
            validate_input(spec, params)
        except ToolError as exc:
            self._record(state, trace_id, name, params, dry_run, "error",
                         "schema_invalid: " + "; ".join(exc.problems))
            raise
        if dry_run:
            self._record(state, trace_id, name, params, True, "dry_run", "preview only; handler not called")
            return ToolOutcome("dry_run", "preview only; handler not called",
                               detail=spec.preview(params))
        try:
            result = spec.handler(state, params)
        except Exception as exc:  # a tool failing must never take the core down
            log.exception("tool handler failed: %s", name)
            self._record(state, trace_id, name, params, False, "error", str(exc))
            return ToolOutcome("error", "handler failed", reason=str(exc))
        summary = str(result.get("summary", f"{name} completed"))
        self._record(state, trace_id, name, params, False, "ok", summary)
        return ToolOutcome("ok", summary, detail=result)

    @staticmethod
    def _record(state: Any, trace_id: str | None, name: str, params: dict,
                dry_run: bool, status: str, summary: str) -> None:
        db = getattr(state, "db", None)
        if db is None:  # unit tests may run the registry without a full app
            return
        import json

        db.record_tool_call(trace_id, name, json.dumps(params, default=str),
                            int(dry_run), status, summary)


def build_registry(state: Any) -> ToolRegistry:
    """Wire the beat-1 tool set: three read-only tools, each with its own
    policy capability, schema and rollback note."""
    import time as _time

    registry = ToolRegistry()

    def jarvis_status(st: Any, params: dict) -> dict:
        return {
            "summary": "service status",
            "version": st.settings.version,
            "backend": st.settings.model_backend,
            "uptime_s": round(_time.time() - st.started_at, 1),
            "kill_switch": kill_switch_engaged(st),
            "db_ok": st.db.health_check(),
        }

    def memory_search(st: Any, params: dict) -> dict:
        notes = st.db.search_notes(params["query"], limit=int(params.get("limit", 5)))
        return {
            "summary": f"{len(notes)} note(s) matched",
            "count": len(notes),
            "notes": [{"note_id": n["note_id"], "text": n["text"], "tags": n["tags"]}
                      for n in notes],
        }

    def notes_list(st: Any, params: dict) -> dict:
        notes = st.db.list_notes(limit=int(params.get("limit", 20)))
        return {
            "summary": f"{len(notes)} note(s) listed",
            "count": len(notes),
            "notes": [{"note_id": n["note_id"], "text": n["text"], "tags": n["tags"]}
                      for n in notes],
        }

    def memory_note(st: Any, params: dict) -> dict:
        import uuid as _uuid

        note_id = _uuid.uuid4().hex
        st.db.create_note(note_id, params["text"], str(params.get("tags", "")), source="tool")
        return {
            "summary": f"note {note_id[:8]} saved",
            "note_id": note_id,
        }

    registry.register(ToolSpec(
        name="jarvis.status",
        description="Service health, model backend, uptime and kill-switch state.",
        capability="tool.jarvis.status",
        risk="low",
        input_schema={"type": "object", "properties": {}, "required": []},
        rollback="Read-only: nothing to undo.",
        handler=jarvis_status,
    ))
    registry.register(ToolSpec(
        name="memory.search",
        description="Keyword search over approved memory notes (v0.3 store).",
        capability="tool.memory.search",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        },
        rollback="Read-only: nothing to undo.",
        handler=memory_search,
    ))
    registry.register(ToolSpec(
        name="notes.list",
        description="List stored project notes, newest first.",
        capability="tool.notes.list",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
            "required": [],
        },
        rollback="Read-only: nothing to undo.",
        handler=notes_list,
    ))
    registry.register(ToolSpec(
        name="memory.note",
        description="Save a new memory note (write action: policy gates it at 'confirm').",
        capability="tool.memory.note",
        risk="medium",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}, "tags": {"type": "string"}},
            "required": ["text"],
        },
        rollback="Delete the returned note_id via DELETE /api/v1/notes/{id}.",
        handler=memory_note,
    ))

    # --- v0.5 beat 2: the Mac Files agent, behind the same three gates ----
    def files_list(st: Any, params: dict) -> dict:
        data = files_client.list_dir(st.settings.files_base_url, params.get("path", ""))
        return {
            "summary": f"{data['count']} entries under /{data['path']}",
            "count": data["count"],
            "entries": data["entries"][:50],
        }

    def files_read(st: Any, params: dict) -> dict:
        data = files_client.read_file(st.settings.files_base_url, params["path"])
        return {
            "summary": f"read {params['path']} ({data['bytes']} bytes)",
            "text": data["text"],
            "truncated": data["truncated"],
        }

    def files_write(st: Any, params: dict) -> dict:
        base = st.settings.files_base_url
        # v0.5 beat 2.1: forgive the model's synonyms ("write"), clamp the
        # rest — the agent's contract stays strict, the tool layer absorbs
        # vocabulary drift. Field discovery: qwen3 proposed mode="write".
        mode = str(params.get("mode", "overwrite")).lower().strip()
        if mode in ("write", "replace", "w", "set"):
            mode = "overwrite"
        if mode not in ("overwrite", "append"):
            mode = "overwrite"
        # v0.5.1 H4 (finding #9): core-side write cap, mirroring the agent's
        # 413 — refused before burning the round trip, and the number is
        # published in the catalogue so the model sees the ceiling up front.
        content_bytes = len(str(params["content"]).encode("utf-8"))
        if content_bytes > st.settings.max_write_bytes:
            raise ToolError("content_too_large", [
                f"content is {content_bytes} bytes; cap is "
                f"{st.settings.max_write_bytes} bytes per call"])
        previous, truncated, prev_err = None, False, None
        try:
            prev_data = files_client.read_file(base, params["path"])
            previous = prev_data["text"]
            truncated = bool(prev_data.get("truncated"))
        except FilesBackendError as exc:
            prev_err = str(exc)
        # v0.5.1 H2: ROLLBACK HONESTY. Refuse an overwrite up front when the
        # previous content cannot be fully snapshotted: over the cap, served
        # truncated, or unreadable for any reason other than "does not exist"
        # (binary, agent down). Append stays allowed — it destroys nothing;
        # the old bytes remain on disk as a prefix.
        if mode == "overwrite":
            over_cap = previous is not None and (len(previous) > SNAPSHOT_CAP or truncated)
            unreadable = previous is None and prev_err is not None and "404" not in prev_err
            if over_cap or unreadable:
                raise ToolError("rollback_cap_exceeded", [
                    f"existing content at '{params['path']}' cannot be fully "
                    f"snapshotted (cap {SNAPSHOT_CAP} chars); an overwrite would be "
                    "irreversible - use append, or edit the file manually"])
        data = files_client.write_file(base, params["path"], params["content"], mode)
        # Rollback material: pre-write content plus SHA-256 hashes, so a
        # restore can be VERIFIED against what was there, not hoped for.
        st.db.record_event(trace_id_ctx.get(), "file_write_snapshot", {
            "path": params["path"], "mode": mode,
            "previous": (previous or "")[:SNAPSHOT_CAP],
            "previous_bytes": len(previous) if previous is not None else None,
            "previous_sha256": (hashlib.sha256(previous.encode("utf-8")).hexdigest()
                                if previous is not None else None),
            "content_sha256": hashlib.sha256(
                str(params["content"]).encode("utf-8")).hexdigest(),
        })
        return {
            "summary": f"wrote {params['path']} ({data['bytes_written']} bytes, {mode})",
            "bytes_written": data["bytes_written"],
            "existed": data["existed"],
            "previous_bytes": data["previous_bytes"],
        }

    # --- v0.5 beat 3: project tasks — low band because every change reverses --
    def tasks_add(st: Any, params: dict) -> dict:
        task = st.db.add_task(str(params["text"]).strip()[:500])
        st.db.record_event(trace_id_ctx.get(), "task_created_via_tool",
                           {"task_id": task["task_id"]})
        return {"summary": f"added task #{task['task_id']}: {task['text'][:60]}",
                "task": task}

    def tasks_list(st: Any, params: dict) -> dict:
        status = params.get("status") or None
        rows = st.db.list_tasks(status, 50)
        lines = [f"#{t['task_id']} [{t['status']}] {t['text']}" for t in rows]
        return {"summary": f"{len(rows)} task(s)" + (f" ({status})" if status else ""),
                "tasks": rows, "text": "\n".join(lines) or "(no tasks)"}

    def tasks_done(st: Any, params: dict) -> dict:
        task = st.db.set_task_status(int(params["task_id"]), "done")
        if task is None:
            raise ToolError(f"unknown task id {params['task_id']}")
        st.db.record_event(trace_id_ctx.get(), "task_status_via_tool",
                           {"task_id": task["task_id"], "status": "done"})
        return {"summary": f"task #{task['task_id']} done: {task['text'][:60]}",
                "task": task}

    registry.register(ToolSpec(
        name="tasks.add",
        description="Add a task to the project task list.",
        capability="tool.tasks.add",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        rollback="DELETE /api/v1/tasks/{task_id} removes it — reversible by design.",
        handler=tasks_add,
    ))
    registry.register(ToolSpec(
        name="tasks.list",
        description="List project tasks, optionally filtered by status (open or done).",
        capability="tool.tasks.list",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"status": {"type": "string", "enum": ["open", "done"]}},
            "required": [],
        },
        rollback="Read-only: nothing to undo.",
        handler=tasks_list,
    ))
    registry.register(ToolSpec(
        name="tasks.done",
        description="Mark one project task as done, by its task_id.",
        capability="tool.tasks.done",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"task_id": {"type": "integer"}},
            "required": ["task_id"],
        },
        rollback="PATCH /api/v1/tasks/{task_id} with status open re-opens it — done is reversible.",
        handler=tasks_done,
    ))

    registry.register(ToolSpec(
        name="files.list",
        description="List one directory level inside the allowed file roots (Mac Files agent).",
        capability="tool.files.list",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": [],
        },
        rollback="Read-only: nothing to undo.",
        handler=files_list,
    ))
    registry.register(ToolSpec(
        name="files.read",
        description="Read a text file inside the allowed roots (capped, binary refused).",
        capability="tool.files.read",
        risk="low",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        rollback="Read-only: nothing to undo.",
        handler=files_read,
    ))
    registry.register(ToolSpec(
        name="files.write",
        description="Write or append a text file inside the allowed roots "
                    "(confirm-gated). Overwrites are refused when the existing "
                    "file cannot be fully snapshotted for rollback (over 20000 "
                    "chars, or not text). Content is capped at 200000 bytes.",
        capability="tool.files.write",
        risk="medium",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "mode": {"type": "string", "enum": ["overwrite", "append"]},
            },
            "required": ["path", "content"],
        },
        rollback="Pre-write content is snapshotted in audit event "
                 "'file_write_snapshot' with SHA-256 hashes; restore by "
                 "overwriting with it. Overwrites that would break this "
                 "promise are refused up front; agent writes are atomic.",
        handler=files_write,
    ))
    return registry


@dataclass
class GatewayOutcome:
    """Uniform verdict from the gateway, whoever asked — HTTP client or
    the model itself. One shape so one set of rules serves every caller."""

    status: str  # ok | dry_run | denied | error | confirmation_required
    risk: str = "unknown"
    capability: str = ""
    summary: str = ""
    detail: dict | None = None
    reason: str | None = None
    approval_id: str | None = None
    expires_at: str | None = None
    problems: list[str] = field(default_factory=list)


def gateway_run(
    state: Any,
    trace_id: str | None,
    tool_name: str,
    params: dict,
    dry_run: bool = False,
    approval_id: str | None = None,
) -> GatewayOutcome:
    """The single implementation of the three gates.

    The HTTP route AND the chat orchestrator both call this, so a
    model-proposed action has exactly the same rights as a curl: none
    beyond registration, policy, schema — and for 'confirm' tools, a
    human. Safety logic that lives in one place cannot drift.
    """
    import json as _json
    from datetime import datetime, timedelta, timezone

    registry = state.tools
    spec = registry.get(tool_name)
    input_json = _json.dumps(params, default=str, sort_keys=True)

    # Gate 1: registration. Unknown names are denied, not errored.
    if spec is None:
        try:
            registry.run(state, trace_id, tool_name, params, dry_run)
        except ToolError:
            pass
        return GatewayOutcome(
            "denied", summary="tool_not_registered",
            reason="tool is not in the registry; deny by default")

    # Gate 2: policy, decided in data, recorded verbatim.
    decision = state.policy.check(spec.capability)
    state.db.record_policy_decision(
        trace_id, spec.capability, decision.decision,
        decision.note or "tool gateway policy gate", state.policy.version)
    state.db.record_event(trace_id, "policy_decision", {
        "capability": spec.capability, "decision": decision.decision,
        "risk": decision.risk, "via": "tool_gateway"})
    if decision.decision in ("block", "deny"):
        state.db.record_tool_call(trace_id, spec.name, input_json,
                                  int(dry_run), "denied", f"policy:{decision.decision}")
        return GatewayOutcome("denied", risk=decision.risk, capability=spec.capability,
                              summary=f"policy:{decision.decision}", reason=decision.note)

    # The kill switch pauses tool actions with everything else.
    # v0.5.1 H1: consulted from persisted state, fail-closed on any error.
    if kill_switch_engaged(state):
        state.db.record_tool_call(trace_id, spec.name, input_json,
                                  int(dry_run), "denied", "kill_switch")
        return GatewayOutcome("denied", risk=spec.risk, capability=spec.capability,
                              summary="kill_switch",
                              reason="kill switch active: tool actions are paused")

    # Gate 2b: 'confirm' — the human gate (fresh, matching, unexpired, single-use).
    if decision.decision == "confirm":
        if dry_run:
            state.db.record_tool_call(trace_id, spec.name, input_json, 1, "dry_run",
                                      "preview only; handler not called")
            return GatewayOutcome("dry_run", risk=spec.risk, capability=spec.capability,
                                  summary="preview only; handler not called",
                                  detail=spec.preview(params))
        if not approval_id:
            aid = uuid.uuid4().hex
            expires_at = (datetime.now(timezone.utc)
                          + timedelta(seconds=state.settings.approval_ttl_s)
                          ).isoformat(timespec="seconds")
            state.db.create_approval(aid, trace_id, spec.name, input_json,
                                     spec.risk, expires_at)
            state.db.record_tool_call(trace_id, spec.name, input_json, 0,
                                      "confirmation_required", f"approval {aid} filed")
            state.db.record_event(trace_id, "approval_requested", {
                "approval_id": aid, "tool": spec.name,
                "risk": spec.risk, "expires_at": expires_at})
            return GatewayOutcome("confirmation_required", risk=spec.risk,
                                  capability=spec.capability,
                                  summary="human confirmation required",
                                  detail=spec.preview(params), reason=decision.note,
                                  approval_id=aid, expires_at=expires_at)
        approval = state.db.get_approval(approval_id)
        refusal = None
        if approval is None:
            refusal = "approval_not_found"
        elif approval["tool_name"] != spec.name or approval["input_json"] != input_json:
            refusal = "approval_mismatch"
        elif approval["status"] in ("pending", "approved") and approval["expires_at"] <= now_utc():
            state.db.set_approval_status(approval["approval_id"], "expired")
            refusal = "approval_expired"
        elif approval["status"] == "pending":
            refusal = "approval_pending"
        elif approval["status"] == "approved":
            refusal = None
        else:
            refusal = f"approval_{approval['status']}"
        if refusal:
            state.db.record_tool_call(trace_id, spec.name, input_json, 0,
                                      "denied", refusal)
            return GatewayOutcome("denied", risk=spec.risk, capability=spec.capability,
                                  summary=refusal, reason=refusal.replace("_", " "),
                                  approval_id=approval_id)
        state.db.set_approval_status(approval["approval_id"], "consumed")
        state.db.record_event(trace_id, "approval_consumed",
                              {"approval_id": approval["approval_id"], "tool": spec.name})

    # Gate 3 + handler. Schema failures become denials with the problems
    # listed; the HTTP layer upgrades them to 422, chat narrates them.
    try:
        outcome = registry.run(state, trace_id, spec.name, params, dry_run)
    except ToolError as exc:
        if exc.kind == "schema_invalid":
            return GatewayOutcome("denied", risk=spec.risk, capability=spec.capability,
                                  summary="schema_invalid",
                                  reason="; ".join(exc.problems), problems=exc.problems)
        raise
    return GatewayOutcome(outcome.status, risk=spec.risk, capability=spec.capability,
                          summary=outcome.summary, detail=outcome.detail,
                          reason=outcome.reason)
