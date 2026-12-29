from __future__ import annotations

import pytest

import db.database as database


class _Result:
    def __init__(self, value=None):
        self._value = value

    def scalar(self):
        return self._value


class _FakeSession:
    def __init__(self, active_role="isense_app"):
        self.active_role = active_role
        self.statements = []
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params))
        if "SELECT current_user" in sql:
            return _Result(self.active_role)
        return _Result()

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def _install_session(monkeypatch, session):
    monkeypatch.setattr(database, "get_engine", lambda: object())
    monkeypatch.setattr(database, "SessionLocal", lambda: session)
    monkeypatch.setattr(database, "_active_connection_mode", "direct")


@pytest.mark.parametrize("user_id,role", [
    ("", "manufacturer"),
    ("   ", "manufacturer"),
    ("user-1", ""),
    ("user-1", "backend_service"),
    ("user-1", "owner"),
    ("user-1", "SUPERUSER"),
])
def test_get_rls_db_rejects_invalid_identity_before_opening_session(monkeypatch, user_id, role):
    def fail_session_creation():
        pytest.fail("Session must not be created for invalid RLS context.")

    monkeypatch.setattr(database, "SessionLocal", fail_session_creation)

    with pytest.raises(ValueError):
        with database.get_rls_db(user_id, role):
            pass


def test_get_rls_db_sets_validated_identity_and_commits(monkeypatch):
    session = _FakeSession()
    _install_session(monkeypatch, session)

    with database.get_rls_db("manufacturer-123", "manufacturer") as yielded:
        assert yielded is session

    assert any("SET LOCAL ROLE isense_app" in sql for sql, _ in session.statements)
    assert any("SELECT current_user" in sql for sql, _ in session.statements)
    assert (
        "SELECT set_config('app.current_user_id', :uid, true)",
        {"uid": "manufacturer-123"},
    ) in session.statements
    assert (
        "SELECT set_config('app.current_role', :rl, true)",
        {"rl": "manufacturer"},
    ) in session.statements
    assert session.committed is True
    assert session.rolled_back is False
    assert session.closed is True


def test_get_rls_db_rolls_back_if_database_role_did_not_switch(monkeypatch):
    session = _FakeSession(active_role="isense")
    _install_session(monkeypatch, session)

    with pytest.raises(RuntimeError, match="RLS role activation failed"):
        with database.get_rls_db("manufacturer-123", "manufacturer"):
            pass

    assert session.committed is False
    assert session.rolled_back is True
    assert session.closed is True
