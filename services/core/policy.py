"""Permission policy engine (blueprint §4 + §18).

Teaching notes
--------------
* The core safety idea of the whole project lives here in miniature:
  the LLM (or any client) *proposes*, the policy engine *decides*.
* Policy is data (YAML), not code. Changing what Jarvis may do is a
  reviewed file edit — versioned in git — never a code change buried
  in a handler.
* Deny by default: a capability that is not listed in the policy file is
  refused. When v0.4 adds the tool gateway, every tool must first earn a
  capability entry here.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

VALID_DECISIONS = {"allow", "block", "deny", "confirm"}


@dataclass(frozen=True)
class PolicyDecision:
    capability: str
    decision: str  # allow | block | deny | confirm
    risk: str
    note: str


class PolicyEngine:
    def __init__(self, data: dict):
        self.version: int = int(data.get("version", 1))
        self.default_decision: str = str(data.get("default_decision", "deny"))
        caps = data.get("capabilities") or {}
        # Tolerate both nested-mapping and list-of-dicts YAML shapes.
        if isinstance(caps, list):
            caps = {c["capability_id"]: c for c in caps if isinstance(c, dict) and "capability_id" in c}
        self.capabilities: dict = caps

    @classmethod
    def from_file(cls, path: Path | str) -> PolicyEngine:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls(data)

    def check(self, capability: str) -> PolicyDecision:
        entry = self.capabilities.get(capability)
        if entry is None:
            return PolicyDecision(
                capability=capability,
                decision=self.default_decision,
                risk="unknown",
                note="capability not present in policy — default decision applied",
            )
        decision = str(entry.get("decision", "deny"))
        if decision not in VALID_DECISIONS:
            decision = "deny"  # malformed policy must never widen access
        return PolicyDecision(
            capability=capability,
            decision=decision,
            risk=str(entry.get("risk", "unknown")),
            note=str(entry.get("note", "")),
        )

    def allowed(self, capability: str) -> bool:
        return self.check(capability).decision == "allow"

    def as_dict(self) -> dict:
        return {
            "version": self.version,
            "default_decision": self.default_decision,
            "capabilities": self.capabilities,
        }
