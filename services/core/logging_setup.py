"""Structured JSON logging with request trace ids.

Teaching notes
--------------
* Every log line is one JSON object -> machine-parseable, greppable, and
  later importable into a dashboard (blueprint: "Observability").
* ``trace_id_ctx`` is a ``ContextVar``: the middleware sets it once per
  request and *every* log line emitted while handling that request
  automatically carries the same trace id. That is how we later prove
  "who asked, what the model proposed, what policy decided".
* On the server, stdout is captured by systemd's journal:
  ``journalctl -u jarvis-core -f`` is your live log viewer.
"""
from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import datetime, timezone

# The trace id for the request currently being handled ("-" outside requests).
trace_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="-")

# Extra fields (passed via ``log.info(..., extra={...})``) that we surface in JSON.
_EXTRA_FIELDS = (
    "event", "method", "path", "status", "latency_ms",
    "session_id", "model", "backend", "detail",
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": getattr(record, "trace_id", None) or trace_id_ctx.get(),
        }
        for key in _EXTRA_FIELDS:
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging(level: str = "INFO") -> None:
    """Configure the ``jarvis`` logger tree. Safe to call multiple times."""
    root = logging.getLogger("jarvis")
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    if root.handlers:  # already configured (e.g. create_app called again in tests)
        root.setLevel(numeric)
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(numeric)
    root.propagate = False
    # Keep uvicorn's per-request access log quiet; our middleware logs JSON instead.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
