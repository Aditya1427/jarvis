"""Jarvis Core service — blueprint v0.1.

Scope (and hard limits) for v0.1:
- Text chat API with sessions, persisted to SQLite.
- Trace ids + structured JSON logs + audit events for every request.
- Deny-by-default YAML permission policy.
- Token-protected kill switch (the blueprint's "human override" rule).
- Project notes with keyword search.
- NO tool execution, NO device access, NO file/shell access. Those arrive
  in v0.4 behind the tool gateway + confirmation flow.
"""
