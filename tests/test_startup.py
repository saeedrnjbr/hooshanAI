"""Verify startup behavior without connecting to any database."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app


def test_database_initialization_finishes_before_requests_in_a_worker(monkeypatch):
    settings = Settings(_env_file=None, api_key="test-key", auto_init_db=True)
    initialized = []

    def initialize():
        # Blocking PostgreSQL setup must run outside the application's event-loop thread.
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        initialized.append(True)

    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.initialize_database", initialize)
    with TestClient(app) as client:
        assert initialized == [True]
        assert client.get("/health/live").json() == {"status": "ok"}


def test_database_setup_failure_prevents_application_startup(monkeypatch):
    settings = Settings(_env_file=None, api_key="test-key", auto_init_db=True)

    def fail_initialization():
        raise RuntimeError("Injected database setup failure")

    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.initialize_database", fail_initialization)
    with pytest.raises(RuntimeError, match="Injected database setup failure"), TestClient(app):
        pytest.fail("The application must not accept requests after database setup fails.")


def test_automatic_setup_can_be_disabled_for_externally_managed_schema(monkeypatch):
    settings = Settings(_env_file=None, api_key="test-key", auto_init_db=False)

    def unexpected_initialization():
        pytest.fail("AUTO_INIT_DB=false must not create tables or run migrations.")

    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.initialize_database", unexpected_initialization)
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
