"""Shared pytest fixtures.

Each test gets a fresh app with:
- a throwaway SQLite file under pytest's tmp_path (never the real data/ dir),
- model_backend=mock (deterministic, no network),
- a known admin token for kill-switch tests,
- _env_file=None so a developer's local .env can't change test behaviour.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from services.core.app import create_app
from services.core.config import Settings

TEST_ADMIN_TOKEN = "test-admin-token"


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        db_path=tmp_path / "test-jarvis.db",
        admin_token=TEST_ADMIN_TOKEN,
        model_backend="mock",
    )


@pytest.fixture()
def app(settings):
    return create_app(settings)


@pytest.fixture()
def client(app) -> TestClient:
    return TestClient(app)


@pytest.fixture()
def admin_headers() -> dict:
    return {"X-Admin-Token": TEST_ADMIN_TOKEN}
