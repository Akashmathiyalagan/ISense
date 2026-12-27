from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from db.database import Base, get_migration_database_url
import db.models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_url() -> str:
    return (get_migration_database_url() or config.get_main_option("sqlalchemy.url") or "").strip()


def _get_connect_args(url: str) -> dict:
    if not url.startswith("postgresql"):
        return {}
    args: dict = {
        "connect_timeout": max(1, int(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "5"))),
    }
    ssl_mode = (os.getenv("DB_SSL_MODE") or "").strip().lower()
    if ssl_mode:
        args["sslmode"] = ssl_mode
    elif "supabase.co" in url.lower():
        args["sslmode"] = "require"
    ssl_root_cert = (os.getenv("DB_SSL_ROOT_CERT") or "").strip()
    if ssl_root_cert:
        args["sslrootcert"] = ssl_root_cert
    return args


def run_migrations_offline() -> None:
    url = get_url()
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    url = get_url()
    if url:
        section["sqlalchemy.url"] = url
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=_get_connect_args(url),
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
