"""
ISense Stage 2.13 / 2.14: Central PostgreSQL Engine, Connection Pool,
Managed PostgreSQL (PgBouncer/Supavisor/SSL) Compatibility & Health Management.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from typing import Any, Dict, Generator, Optional
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

logger = logging.getLogger("isense_db")

VALID_SSL_MODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
VALID_CONNECTION_MODES = {"auto", "direct", "transaction_pooler"}


class Base(DeclarativeBase):
    pass


_engine: Optional[Engine] = None
_active_connection_mode: str = "direct"
_active_statement_timeout_ms: int = 15000
SessionLocal = sessionmaker(autoflush=False, autocommit=False, expire_on_commit=False)


def get_database_url() -> str:
    return (os.getenv("DATABASE_URL") or "").strip()


def get_migration_database_url() -> str:
    return (os.getenv("MIGRATION_DATABASE_URL") or get_database_url()).strip()


def mask_database_url(url: str) -> str:
    """Return a safe representation of a database URL with password masked."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if parts.password is not None:
            user = parts.username or ""
            host = parts.hostname or ""
            port = f":{parts.port}" if parts.port else ""
            netloc = f"{user}:***@{host}{port}" if user else f"{host}{port}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        return raw
    except Exception:
        return "<masked-database-url>"


def detect_connection_mode(url: str, explicit_mode: Optional[str] = None) -> str:
    mode = (explicit_mode if explicit_mode is not None else os.getenv("DB_CONNECTION_MODE", "auto")).strip().lower()
    if mode not in VALID_CONNECTION_MODES:
        raise ValueError(f"Unsupported DB_CONNECTION_MODE: {mode!r}. Expected one of {sorted(VALID_CONNECTION_MODES)}.")
    if mode != "auto":
        return mode
    lowered = (url or "").lower()
    if ":6543/" in lowered or "pooler.supabase.com" in lowered or "pgbouncer=true" in lowered:
        return "transaction_pooler"
    return "direct"


def _resolve_ssl_mode(url: str, connection_mode: str) -> str:
    raw = (os.getenv("DB_SSL_MODE") or "").strip().lower()
    if raw:
        if raw not in VALID_SSL_MODES:
            raise ValueError(f"Unsupported DB_SSL_MODE: {raw!r}. Expected one of {sorted(VALID_SSL_MODES)}.")
        return raw
    lowered = (url or "").lower()
    if "supabase.co" in lowered or "pooler.supabase.com" in lowered or connection_mode == "transaction_pooler":
        return "require"
    return "prefer"


def _resolve_prepare_threshold(connection_mode: str) -> Optional[int]:
    raw = os.getenv("DB_PREPARE_THRESHOLD")
    if raw is not None and raw.strip() != "":
        val = raw.strip().lower()
        if val in {"none", "off", "disabled"}:
            return None
        parsed = int(val)
        if parsed < 0:
            raise ValueError("DB_PREPARE_THRESHOLD must be >= 0 or 'none'.")
        return parsed
    # Disable psycopg3 prepared statements under transaction poolers (e.g. PgBouncer / Supavisor port 6543)
    if connection_mode == "transaction_pooler":
        return None
    return 5


def validate_database_config(*, require_url: bool = False) -> Dict[str, Any]:
    """Validate database configuration from environment variables without exposing secrets."""
    url = get_database_url()
    if require_url and not url:
        raise ValueError("DATABASE_URL is required but not configured.")
    conn_mode = detect_connection_mode(url)
    ssl_mode = _resolve_ssl_mode(url, conn_mode)
    prepare_threshold = _resolve_prepare_threshold(conn_mode)
    pool_size = int(os.getenv("DB_POOL_SIZE", "10"))
    max_overflow = int(os.getenv("DB_MAX_OVERFLOW", "20"))
    pool_timeout = int(os.getenv("DB_POOL_TIMEOUT_SECONDS", "10"))
    pool_recycle = int(os.getenv("DB_POOL_RECYCLE_SECONDS", "1800"))
    connect_timeout = int(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "5"))
    stmt_timeout_ms = int(os.getenv("DB_STATEMENT_TIMEOUT_MS", "15000"))

    if pool_size < 1:
        raise ValueError("DB_POOL_SIZE must be >= 1.")
    if max_overflow < 0:
        raise ValueError("DB_MAX_OVERFLOW must be >= 0.")
    if pool_timeout < 1:
        raise ValueError("DB_POOL_TIMEOUT_SECONDS must be >= 1.")
    if pool_recycle < 30:
        raise ValueError("DB_POOL_RECYCLE_SECONDS must be >= 30.")
    if connect_timeout < 1:
        raise ValueError("DB_CONNECT_TIMEOUT_SECONDS must be >= 1.")
    if stmt_timeout_ms < 1000:
        raise ValueError("DB_STATEMENT_TIMEOUT_MS must be >= 1000.")

    return {
        "configured": bool(url),
        "maskedUrl": mask_database_url(url),
        "connectionMode": conn_mode,
        "sslMode": ssl_mode,
        "prepareThreshold": prepare_threshold,
        "poolSize": pool_size,
        "maxOverflow": max_overflow,
        "poolTimeoutSeconds": pool_timeout,
        "poolRecycleSeconds": pool_recycle,
        "connectTimeoutSeconds": connect_timeout,
        "statementTimeoutMs": stmt_timeout_ms,
        "migrationUrlConfigured": bool((os.getenv("MIGRATION_DATABASE_URL") or "").strip()),
    }


def get_db_config_summary() -> Dict[str, Any]:
    """Return non-sensitive database configuration summary for health/diagnostics."""
    return validate_database_config(require_url=False)


def init_db_engine(database_url: Optional[str] = None) -> Optional[Engine]:
    global _engine, _active_connection_mode, _active_statement_timeout_ms
    url = (database_url if database_url is not None else get_database_url()).strip()
    if not url:
        _engine = None
        return None

    conn_mode = detect_connection_mode(url)
    ssl_mode = _resolve_ssl_mode(url, conn_mode)
    prepare_threshold = _resolve_prepare_threshold(conn_mode)
    pool_size = max(1, int(os.getenv("DB_POOL_SIZE", "10")))
    max_overflow = max(0, int(os.getenv("DB_MAX_OVERFLOW", "20")))
    pool_timeout = max(1, int(os.getenv("DB_POOL_TIMEOUT_SECONDS", "10")))
    pool_recycle = max(30, int(os.getenv("DB_POOL_RECYCLE_SECONDS", "1800")))
    connect_timeout = max(1, int(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "5")))
    stmt_timeout_ms = max(1000, int(os.getenv("DB_STATEMENT_TIMEOUT_MS", "15000")))

    _active_connection_mode = conn_mode
    _active_statement_timeout_ms = stmt_timeout_ms

    connect_args: Dict[str, Any] = {}
    if url.startswith("postgresql"):
        connect_args = {
            "connect_timeout": connect_timeout,
            "sslmode": ssl_mode,
        }
        ssl_root_cert = (os.getenv("DB_SSL_ROOT_CERT") or "").strip()
        if ssl_root_cert:
            connect_args["sslrootcert"] = ssl_root_cert
        if prepare_threshold is None or prepare_threshold != 5:
            connect_args["prepare_threshold"] = prepare_threshold
        # Transaction poolers (PgBouncer/Supavisor) reject startup options; direct mode supports startup GUC
        if conn_mode == "direct":
            connect_args["options"] = f"-c statement_timeout={stmt_timeout_ms}"

    _engine = create_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
        pool_recycle=pool_recycle,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    SessionLocal.configure(bind=_engine)
    return _engine


def get_engine() -> Optional[Engine]:
    global _engine
    if _engine is None and get_database_url():
        return init_db_engine()
    return _engine


@contextmanager
def get_db() -> Generator[Session, None, None]:
    eng = get_engine()
    if eng is None:
        raise RuntimeError("PostgreSQL DATABASE_URL is not configured.")
    session = SessionLocal()
    try:
        if _active_connection_mode == "transaction_pooler":
            session.execute(text(f"SET LOCAL statement_timeout = {int(_active_statement_timeout_ms)}"))
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


RLS_APPLICATION_ROLES = frozenset({
    "manufacturer",
    "reviewer",
    "admin",
    "security_admin",
    "super_admin",
})


@contextmanager
def get_rls_db(user_id: str, role: str) -> Generator[Session, None, None]:
    """Yield a transaction scoped to isense_app and a validated authenticated identity.

    This helper is deliberately fail-closed: callers must provide a non-empty user
    identifier and a canonical application role. The role and identity are applied
    with transaction-local settings so pooled connections cannot retain tenant
    context after the transaction ends.
    """
    normalized_user_id = str(user_id or "").strip()
    normalized_role = str(role or "").strip().lower()
    if not normalized_user_id:
        raise ValueError("RLS user_id must not be empty.")
    if normalized_role not in RLS_APPLICATION_ROLES:
        raise ValueError("Unsupported RLS application role.")

    eng = get_engine()
    if eng is None:
        raise RuntimeError("PostgreSQL DATABASE_URL is not configured.")
    session = SessionLocal()
    try:
        if _active_connection_mode == "transaction_pooler":
            session.execute(text(f"SET LOCAL statement_timeout = {int(_active_statement_timeout_ms)}"))
        session.execute(text("SET LOCAL ROLE isense_app"))
        active_role = session.execute(text("SELECT current_user")).scalar()
        if active_role != "isense_app":
            raise RuntimeError("PostgreSQL RLS role activation failed.")
        session.execute(
            text("SELECT set_config('app.current_user_id', :uid, true)"),
            {"uid": normalized_user_id},
        )
        session.execute(
            text("SELECT set_config('app.current_role', :rl, true)"),
            {"rl": normalized_role},
        )
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_db_health() -> Dict[str, Any]:
    eng = get_engine()
    if eng is None:
        return {"configured": False, "connected": False, "latencyMs": None}
    t0 = time.perf_counter()
    try:
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "configured": True,
            "connected": True,
            "latencyMs": latency_ms,
            "connectionMode": _active_connection_mode,
        }
    except Exception as exc:
        logger.warning("PostgreSQL health check failed: %s", type(exc).__name__)
        return {
            "configured": True,
            "connected": False,
            "latencyMs": None,
            "connectionMode": _active_connection_mode,
        }
