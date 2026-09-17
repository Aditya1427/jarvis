"""Configuration loader.

Teaching notes
--------------
* All settings come from environment variables prefixed with ``JARVIS_``
  or from a ``.env`` file at the repo root. Secrets (like the admin token)
  are NEVER hard-coded and ``.env`` is git-ignored.
* ``pydantic-settings`` validates types for us: if someone sets
  ``JARVIS_PORT=abc`` the app refuses to start with a clear error instead
  of failing mysteriously later.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root = two levels up from this file (services/core/config.py -> repo)
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="JARVIS_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- identity -------------------------------------------------------
    app_name: str = "Jarvis Core"
    version: str = "0.1.0"
    environment: str = "development"  # development | test | production
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # --- storage & prompts ----------------------------------------------
    db_path: Path = PROJECT_ROOT / "data" / "jarvis.db"
    system_prompt_path: Path = PROJECT_ROOT / "prompts" / "system_v2_tools.md"
    policy_path: Path = PROJECT_ROOT / "policies" / "policy.yaml"

    # --- model backend ----------------------------------------------------
    # "mock"    -> deterministic echo backend, zero dependencies (default).
    # "ollama"  -> call a real local model server (on this machine or the Mac).
    model_backend: str = "mock"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:1.5b"
    request_timeout_s: float = 60.0
    history_max_messages: int = 10  # how much conversation context we resend
    # v0.3 memory: how many recent notes the evidence ranker scans per query.
    # Personal scale stays small; raise it only when a measurement asks.
    memory_candidate_limit: int = 200
    memory_enabled: bool = True       # per-feature kill switch for chat injection
    memory_evidence_limit: int = 3    # max notes injected into one prompt
    # Reasoning ("think") toggle for models that support it (e.g. Qwen3).
    # None = omit the field entirely (model's own default); True/False = force.
    ollama_think: bool | None = None

    # --- voice pipeline (v0.2) -------------------------------------------------
    # The voice microservice (faster-whisper) runs on the Mac; the Dell proxies
    # browser audio to it over the LAN. Keep audio out of the 3.2 GB box.
    voice_base_url: str = "http://127.0.0.1:8100"
    files_base_url: str = "http://127.0.0.1:8101"  # v0.5: Mac Files agent
    voice_timeout_s: float = 30.0

    # --- safety -----------------------------------------------------------
    admin_token: str = "change-me"  # protects admin endpoints; set a long random string in .env
    kill_switch_enabled: bool = False  # initial state; can be toggled at runtime
    approval_ttl_s: int = 300  # v0.4: a confirmation expires if not used in time
    # v0.5.1 H4: resource caps (review finding #9 — cheap exhaustion guards;
    # rate limiting waits until the phone exists and real concurrency begins).
    max_write_bytes: int = 200_000     # core-side mirror of the agent's write cap
    max_audio_bytes: int = 10_000_000  # ~10 MB per transcription upload
    max_open_tasks: int = 100          # sanity cap on the open-task list


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance for the whole process."""
    return Settings()
