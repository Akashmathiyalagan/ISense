import os
import threading
import time
import pytest
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as SATimeoutError

from db import database as db_mod


def test_database_url_masking_and_config_validation(monkeypatch):
    masked = db_mod.mask_database_url("postgresql+psycopg://isense:SuperSecretPass123@db.example.supabase.co:5432/isense")
    assert "SuperSecretPass123" not in masked
    assert "***" in masked
    assert "db.example.supabase.co:5432/isense" in masked

    monkeypatch.setenv("DATABASE_URL", "")
    with pytest.raises(ValueError, match="DATABASE_URL is required"):
        db_mod.validate_database_config(require_url=True)

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://isense:secret@localhost:5432/isense")
    monkeypatch.setenv("DB_SSL_MODE", "invalid_mode")
    with pytest.raises(ValueError, match="Unsupported DB_SSL_MODE"):
        db_mod.validate_database_config()

    monkeypatch.setenv("DB_SSL_MODE", "require")
    monkeypatch.setenv("DB_CONNECTION_MODE", "invalid_conn")
    with pytest.raises(ValueError, match="Unsupported DB_CONNECTION_MODE"):
        db_mod.validate_database_config()

    monkeypatch.setenv("DB_CONNECTION_MODE", "auto")
    monkeypatch.setenv("DB_POOL_SIZE", "0")
    with pytest.raises(ValueError, match="DB_POOL_SIZE"):
        db_mod.validate_database_config()


def test_managed_pooler_detection_and_prepare_threshold(monkeypatch):
    # Direct local connection
    local_url = "postgresql+psycopg://isense:secret@postgres:5432/isense"
    assert db_mod.detect_connection_mode(local_url, "auto") == "direct"
    monkeypatch.setenv("DATABASE_URL", local_url)
    monkeypatch.delenv("DB_SSL_MODE", raising=False)
    monkeypatch.delenv("DB_PREPARE_THRESHOLD", raising=False)
    monkeypatch.setenv("DB_CONNECTION_MODE", "auto")
    cfg_local = db_mod.get_db_config_summary()
    assert cfg_local["connectionMode"] == "direct"
    assert cfg_local["sslMode"] == "prefer"
    assert cfg_local["prepareThreshold"] == 5

    # Managed Supabase transaction pooler (port 6543)
    pooler_url = "postgresql+psycopg://postgres.proj:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres"
    assert db_mod.detect_connection_mode(pooler_url, "auto") == "transaction_pooler"
    monkeypatch.setenv("DATABASE_URL", pooler_url)
    cfg_pooler = db_mod.get_db_config_summary()
    assert cfg_pooler["connectionMode"] == "transaction_pooler"
    assert cfg_pooler["sslMode"] == "require"
    assert cfg_pooler["prepareThreshold"] is None


def test_transaction_pooler_mode_live_pg_and_rollback(monkeypatch):
    cur_url = db_mod.get_database_url()
    if not cur_url:
        pytest.skip("DATABASE_URL not configured")

    orig_mode = os.getenv("DB_CONNECTION_MODE")
    try:
        monkeypatch.setenv("DB_CONNECTION_MODE", "transaction_pooler")
        monkeypatch.setenv("DB_SSL_MODE", "prefer")
        eng = db_mod.init_db_engine(cur_url)
        assert eng is not None
        assert db_mod._active_connection_mode == "transaction_pooler"

        with db_mod.get_db() as s:
            timeout_val = s.execute(text("SHOW statement_timeout")).scalar_one()
            assert timeout_val

        # Verify failed transaction rolls back cleanly and connection remains usable
        with pytest.raises(ZeroDivisionError):
            with db_mod.get_db() as s:
                s.execute(text("SELECT 1"))
                raise ZeroDivisionError("simulated failure")

        health = db_mod.check_db_health()
        assert health["connected"] is True
        assert health["connectionMode"] == "transaction_pooler"
    finally:
        if orig_mode is None:
            monkeypatch.delenv("DB_CONNECTION_MODE", raising=False)
        else:
            monkeypatch.setenv("DB_CONNECTION_MODE", orig_mode)
        db_mod.init_db_engine(cur_url)


def test_connection_pool_exhaustion_and_recovery(monkeypatch):
    cur_url = db_mod.get_database_url()
    if not cur_url:
        pytest.skip("DATABASE_URL not configured")

    try:
        monkeypatch.setenv("DB_POOL_SIZE", "1")
        monkeypatch.setenv("DB_MAX_OVERFLOW", "0")
        monkeypatch.setenv("DB_POOL_TIMEOUT_SECONDS", "1")
        eng = db_mod.init_db_engine(cur_url)
        assert eng is not None

        with eng.connect() as held_conn:
            held_conn.execute(text("SELECT 1"))
            with pytest.raises(SATimeoutError):
                with eng.connect():
                    pass

        # After releasing held_conn, pool recovers immediately
        health = db_mod.check_db_health()
        assert health["connected"] is True
    finally:
        monkeypatch.delenv("DB_POOL_SIZE", raising=False)
        monkeypatch.delenv("DB_MAX_OVERFLOW", raising=False)
        monkeypatch.delenv("DB_POOL_TIMEOUT_SECONDS", raising=False)
        db_mod.init_db_engine(cur_url)
