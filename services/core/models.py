"""Typed request/response models (pydantic v2).

Teaching notes
--------------
* Every endpoint declares exactly what it accepts and returns. Invalid input
  is rejected automatically with HTTP 422 and a precise error body — this is
  the blueprint's "typed request/response models" acceptance criterion.
* Constraints here are the first layer of safety: max lengths stop accidental
  megabyte payloads from reaching the model or the database.
"""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


# --- chat -------------------------------------------------------------------
class ChatRequest(BaseModel):
    session_id: str | None = Field(
        default=None,
        description="Omit to start a new session; pass an existing id to continue it.",
        pattern=r"^[A-Za-z0-9_-]{1,64}$",
    )
    message: str = Field(min_length=1, max_length=4000)
    client_info: str = Field(default="api", max_length=120)


class ChatResponse(BaseModel):
    session_id: str
    trace_id: str
    reply: str
    model: str
    backend: str
    latency_ms: int
    created_at: str
    # v0.3 beat 2 — provenance transparency: which notes the model saw.
    # Default keeps old clients/tests working; the UI grows sources in beat 3.
    memory_note_ids: list[str] = Field(default_factory=list)
    # v0.4 beat 3 — what the model proposed and what the gates decided.
    action: dict | None = None


class MessageOut(BaseModel):
    id: int
    trace_id: str
    role: str
    content: str
    model: str | None = None
    latency_ms: int | None = None
    created_at: str


# --- notes --------------------------------------------------------------------
class NoteCreate(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    tags: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for tag in v:
            tag = tag.strip().lower().replace(",", "")[:32]
            if tag and tag not in out:
                out.append(tag)
        if len(out) > 10:
            raise ValueError("at most 10 tags per note")
        return out


class NoteOut(BaseModel):
    note_id: str
    text: str
    tags: list[str]
    source: str
    created_at: str
    updated_at: str


class NoteSearchResponse(BaseModel):
    query: str
    count: int
    notes: list[NoteOut]


class NoteDeleteResponse(BaseModel):
    note_id: str
    deleted: bool


# --- memory (v0.3): ranked evidence with provenance ---------------------------
class EvidenceItem(BaseModel):
    note_id: str          # the citation handle: [note:<id>]
    score: float          # fraction of question content-words covered
    snippet: str          # one-line preview of the note text
    tags: list[str]
    updated_at: str


class EvidenceResponse(BaseModel):
    question: str
    count: int
    evidence: list[EvidenceItem]


# --- health & admin -------------------------------------------------------------
class HealthResponse(BaseModel):
    status: str  # ok | degraded | halted
    app: str
    version: str
    environment: str
    backend: str
    model: str
    uptime_s: float
    kill_switch: bool
    db_ok: bool
    policy_version: int


class KillSwitchRequest(BaseModel):
    enabled: bool


class VoiceSpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


# --- v0.4 tool gateway ---------------------------------------------------------
class ToolSpecOut(BaseModel):
    """The public face of a registered tool: contract, risk, undo."""

    name: str
    description: str
    capability: str
    risk: str
    input_schema: dict
    rollback: str


class ToolRunRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=64)
    input: dict = Field(default_factory=dict)
    dry_run: bool = False
    approval_id: str | None = None  # beat 2: retry token for confirm-gated tools


class ToolRunResponse(BaseModel):
    tool: str
    status: str  # ok | dry_run | denied | error | confirmation_required
    dry_run: bool
    risk: str
    capability: str
    summary: str
    detail: dict | None = None
    reason: str | None = None
    approval_id: str | None = None
    expires_at: str | None = None
    trace_id: str


class ApprovalDecideRequest(BaseModel):
    approve: bool


class ApprovalOut(BaseModel):
    approval_id: str
    tool_name: str
    input: dict
    risk: str
    status: str  # pending | approved | denied | expired | consumed
    requested_at: str
    expires_at: str
    decided_by: str | None = None


# --- v0.5 beat 3: project tasks ------------------------------------------------
class TaskCreate(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class TaskStatusUpdate(BaseModel):
    status: str = Field(pattern="^(open|done)$")


class TaskOut(BaseModel):
    task_id: int
    text: str
    status: str
    created_at: str
    updated_at: str


class TaskListResponse(BaseModel):
    count: int
    tasks: list[TaskOut]


class TaskDeleteResponse(BaseModel):
    task_id: int
    deleted: bool
