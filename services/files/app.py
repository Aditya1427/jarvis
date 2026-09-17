"""Jarvis Files agent — allowed-folder file access for blueprint v0.5.

Runs on the **Mac** (the machine whose folders the assistant serves),
not the Dell — DR-001 again: put each workload where the data lives.
The Dell's Jarvis Core proxies tool calls here over the tailnet, exactly
like it proxies audio to the voice service.

Endpoints:
    GET  /health        service + configured roots
    GET  /list?path=    one-level listing inside the allowed roots
    GET  /read?path=    text of one file (size-capped, binary refused)
    POST /write         {path, content, mode: overwrite|append}

Design notes (teaching)
-----------------------
* **The roots are the permission boundary.** Every request path is
  resolved (symlinks followed) and then required to sit inside one of
  ``JARVIS_FILES_ROOTS``; anything else is 403 before any I/O happens.
  Policy decides *whether* a tool may touch files at all; this service
  decides *where* on disk that may ever mean. Two layers, two questions.
* Resolve-then-prefix defeats the classic escapes: ``../..`` collapses
  during resolution, and a symlink pointing outside the roots resolves
  outside them — the prefix check catches both.
* Reads are capped (``max_read_bytes``) and binary files are refused:
  a summariser needs text, and a text-only contract keeps the model's
  context (and the audit trail) sane.
* Writes return what they did (bytes, mode) so the core's tool layer can
  narrate and roll back: overwrite's rollback is the previous content,
  which the core snapshots before calling us (beat 2).
"""
from __future__ import annotations

import logging
import os
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("jarvis.files")


class FileSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="JARVIS_FILES_", extra="ignore")

    roots: str = "~/Documents/Jarvis"   # comma-separated allowed folders
    host: str = "0.0.0.0"               # tailnet/LAN-reachable for the Dell
    port: int = 8101
    max_read_bytes: int = 200_000       # ~200 KB of text per read
    max_write_bytes: int = 200_000


class WriteRequest(BaseModel):
    """Module level, on purpose — see the voice service's TtsRequest note."""

    path: str = Field(min_length=1, max_length=400)
    content: str = Field(max_length=200_000)
    mode: str = Field(default="overwrite", pattern="^(overwrite|append)$")


class FilesAgent:
    """The boundary keeper: roots, resolution, and refusal."""

    def __init__(self, settings: FileSettings):
        self.settings = settings
        self.roots: list[Path] = []
        for raw in settings.roots.split(","):
            raw = raw.strip()
            if not raw:
                continue
            root = Path(raw).expanduser().resolve()
            root.mkdir(parents=True, exist_ok=True)
            self.roots.append(root)
        if not self.roots:
            raise RuntimeError("JARVIS_FILES_ROOTS is empty — refuse to start unbounded")

    def safe_path(self, rel: str) -> Path:
        """Resolve a request path and prove it lives inside a root."""
        candidate = Path(rel)
        if candidate.is_absolute():
            raise HTTPException(status_code=403, detail={
                "error": "path_outside_roots", "detail": "absolute paths are not requestable"})
        # Resolve against the first root that contains the (collapsed) rel
        # path lexically, so '../x' from root A cannot land in root B.
        target = None
        for root in self.roots:
            probe = (root / rel).resolve()
            try:
                probe.relative_to(root)
                target = probe
                break
            except ValueError:
                continue
        if target is None:
            raise HTTPException(status_code=403, detail={
                "error": "path_outside_roots",
                "detail": "resolved path escapes every allowed root"})
        return target

    def root_of(self, path: Path) -> Path:
        for root in self.roots:
            try:
                path.relative_to(root)
                return root
            except ValueError:
                continue
        raise HTTPException(status_code=403, detail={"error": "path_outside_roots"})


def create_app(settings: FileSettings | None = None) -> FastAPI:
    settings = settings or FileSettings()
    agent = FilesAgent(settings)
    app = FastAPI(title="Jarvis Files agent", version="0.5.0")
    app.state.agent = agent
    app.state.settings = settings

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "service": "jarvis-files",
            "roots": [str(r) for r in agent.roots],
            "max_read_bytes": settings.max_read_bytes,
        }

    @app.get("/list")
    async def list_dir(path: str = Query(default=""), limit: int = Query(default=200, le=1000)) -> dict:
        target = agent.safe_path(path or ".")
        if not target.is_dir():
            raise HTTPException(status_code=404, detail={"error": "not_a_directory"})
        root = agent.root_of(target)
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: p.name)[:limit]:
            try:
                st = child.stat()
            except OSError:
                continue
            entries.append({
                "path": str(child.relative_to(root)),
                "name": child.name,
                "type": "dir" if child.is_dir() else "file",
                "size": st.st_size,
                "mtime": int(st.st_mtime),
            })
        return {"path": str(target.relative_to(root)), "count": len(entries), "entries": entries}

    @app.get("/read")
    async def read(path: str = Query(min_length=1)) -> dict:
        target = agent.safe_path(path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail={"error": "not_found"})
        size = target.stat().st_size
        raw = target.read_bytes()[: settings.max_read_bytes]
        if b"\x00" in raw[:8192]:
            raise HTTPException(status_code=415, detail={
                "error": "binary_file", "detail": "the files agent serves text only"})
        return {
            "path": path,
            "bytes": size,
            "truncated": size > len(raw),
            "text": raw.decode("utf-8", errors="replace"),
        }

    @app.post("/write")
    async def write(body: WriteRequest) -> dict:
        if len(body.content.encode("utf-8")) > settings.max_write_bytes:
            raise HTTPException(status_code=413, detail={"error": "content_too_large"})
        target = agent.safe_path(body.path)
        root = agent.root_of(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.is_file()
        previous_bytes = target.stat().st_size if existed else 0
        # v0.5.1 H2: atomic write — temp file in the SAME directory, then
        # os.replace (atomic on POSIX). A crash mid-write can never leave a
        # half-written file: either the old file survives intact or the new
        # one exists complete. Append is read-concat-replace: atomic too.
        if body.mode == "append" and existed:
            new_text = target.read_text(encoding="utf-8") + body.content
        else:
            new_text = body.content
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".jarvis-write-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(new_text)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise HTTPException(status_code=500, detail={"error": "write_failed"})
        log.info("file written", extra={
            "event": "file_write", "path": str(target.relative_to(root)),
            "mode": body.mode, "bytes": len(body.content)})
        return {
            "path": str(target.relative_to(root)),
            "mode": body.mode,
            "bytes_written": len(body.content),
            "existed": existed,
            "previous_bytes": previous_bytes,
        }

    return app
