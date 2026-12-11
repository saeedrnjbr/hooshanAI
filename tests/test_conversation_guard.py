"""Regression tests: no long row lock and no orphaned conversation lock."""
from contextlib import contextmanager
from uuid import uuid4

import pytest
from app.errors import ServiceError
from app.services import chat_history, streaming


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class FakeConnection:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.calls = []
        self.invalidated = False

    def execution_options(self, **kwargs):
        assert kwargs["isolation_level"] == "AUTOCOMMIT"
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params):
        sql = str(query)
        self.calls.append((sql, params["key"]))
        return FakeResult(self.allowed if "pg_try_advisory_lock" in sql else True)

    def invalidate(self):
        self.invalidated = True


class FakeEngine:
    def __init__(self, conn):
        self.conn = conn

    def connect(self):
        return self.conn


def test_guard_unlocks_even_on_exception(monkeypatch):
    conn = FakeConnection()
    monkeypatch.setattr(chat_history, "get_engine", lambda: FakeEngine(conn))
    with pytest.raises(ValueError):
        with chat_history.conversation_guard(uuid4()):
            raise ValueError("provider failed")
    assert len(conn.calls) == 2
    assert "pg_try_advisory_lock" in conn.calls[0][0]
    assert "pg_advisory_unlock" in conn.calls[1][0]
    assert conn.calls[0][1] == conn.calls[1][1]


def test_guard_rejects_concurrent_message_without_unlocking_other_owner(monkeypatch):
    conn = FakeConnection(allowed=False)
    monkeypatch.setattr(chat_history, "get_engine", lambda: FakeEngine(conn))
    with pytest.raises(ServiceError) as raised:
        with chat_history.conversation_guard(uuid4()):
            pass
    assert raised.value.code == "conversation_busy"
    assert len(conn.calls) == 1


def test_stream_cancel_releases_guard(monkeypatch):
    events = []

    @contextmanager
    def guard(_):
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    def fake_inner(*_):
        try:
            yield "event: sources\\ndata: {}\\n\\n"
            yield "event: token\\ndata: {}\\n\\n"
        finally:
            events.append("inner closed")

    monkeypatch.setattr(streaming, "conversation_guard", guard)
    monkeypatch.setattr(streaming, "_conversation_stream_under_guard", fake_inner)
    gen = streaming.conversation_stream(uuid4(), "user", object(), object())
    next(gen)
    gen.close()
    assert events == ["lock", "inner closed", "unlock"]
