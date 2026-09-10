"""v0.4 beat 3 — model-proposed actions: parse, gate, narrate.

The blueprint's separation of thinking from acting, in code:
    "The LLM proposes actions; a permission engine decides whether an
     action is allowed, needs confirmation, or is blocked."

A reply may contain ONE proposed action, as a fenced json block:

    ```json
    {"action": {"tool": "memory.search", "input": {"query": "tailscale"}}}
    ```

The proposal is *parsed, never trusted*: it enters ``gateway_run`` — the
same three gates an HTTP client faces — and the verdict is narrated back
into the conversation as a plain-language ``[action] …`` line, so the
chat history always shows what was proposed and what the gates said.
Prompt injection through retrieved notes therefore has exactly one
outcome against the registry: refusal, audited.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .tools import GatewayOutcome, gateway_run

log = logging.getLogger("jarvis.actions")

_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def parse_proposed_action(text: str) -> dict | None:
    """Extract {"tool": ..., "input": ...} from a reply, or None.

    Tolerant on purpose: fenced block first, then a bare whole-reply JSON
    object. Malformed json, missing/odd ``action`` keys, non-dict inputs —
    all become None (or a denial later at the schema gate). A proposal we
    cannot parse is a proposal we do not run.
    """
    if not text:
        return None
    candidates = [m.group(1) for m in _FENCE_RE.finditer(text)]
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        action = obj.get("action")
        if not isinstance(action, dict):
            continue
        tool = action.get("tool")
        params = action.get("input", {})
        if isinstance(tool, str) and tool.strip() and isinstance(params, dict):
            return {"tool": tool.strip(), "input": params}
    return None


def act_on_proposal(state: Any, trace_id: str | None, proposal: dict) -> tuple[GatewayOutcome, str]:
    """Run a parsed proposal through the gateway and narrate the verdict."""
    outcome = gateway_run(state, trace_id, proposal["tool"], proposal["input"])
    state.db.record_event(trace_id, "action.proposed",
                          {"tool": proposal["tool"], "status": outcome.status})
    if outcome.status == "ok":
        line = f"[action] ran {proposal['tool']}: {outcome.summary}"
    elif outcome.status == "dry_run":
        line = f"[action] previewed {proposal['tool']} (dry run): {outcome.summary}"
    elif outcome.status == "confirmation_required":
        line = (f"[action] {proposal['tool']} needs your confirmation before it runs — "
                f"approval {outcome.approval_id} filed (see the Approvals panel; "
                f"expires {outcome.expires_at}). Once approved, it executes on the "
                f"next run carrying that approval id.")
    elif outcome.status == "error":
        line = f"[action] {proposal['tool']} failed: {outcome.summary}"
    else:
        line = (f"[action] refused {proposal['tool']}: {outcome.summary}"
                f" — {outcome.reason or 'policy'}")
    log.info("model-proposed action", extra={
        "event": "action_proposed", "tool": proposal["tool"], "status": outcome.status})
    return outcome, line
