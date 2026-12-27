# ISense — Stage 2.14: Managed PostgreSQL Compatibility & Production Readiness Report

**Application Directory:** `D:\ISense-Local\ISense\Bis_model3`  
**Date:** `2026-12-26`  
**Architecture:** Option C — Local PostgreSQL 16 Development + Future Supabase Managed PostgreSQL Production  
**Database Stack:** SQLAlchemy 2.x, `psycopg[binary]`, Alembic, PostgreSQL 16, Docker Compose  
**Alembic Head:** `0003_stage2_13_closure_hardening (head)`  
**Final Acceptance Decision:** **CONDITIONALLY COMPLETE** *(Local + Managed-PG compatibility engineering and all 267 backend tests + fresh Alembic + frontend build verified; external production prerequisites—Supabase provisioning, live SSL/pooler validation against target Supabase instance, and legal retention approval—remain pending by design.)*

---

## 1. Executive Summary

Stage 2.14 prepares ISense for seamless transition from local Docker PostgreSQL 16 to Supabase Managed PostgreSQL (or any managed PostgreSQL 16 provider) through a single centralised SQLAlchemy 2.x + `psycopg` 3 configuration layer without introducing any Supabase SDK or Supabase Auth dependencies.

---

## 2. Stage 2.13 Baseline Verification

- **Alembic Head:** `0003_stage2_13_closure_hardening (head)` (`0001_initial_schema -> 0002_stage2_13_complete_schema -> 0003_stage2_13_closure_hardening`).
- **PostgreSQL Schema & RLS:** `48` public tables (`47` application tables with `RLS` and `FORCE RLS`, `188` RLS policies), `isense_app` & `isense_archiver` (`NOSUPERUSER`, `NOBYPASSRLS`).
- **Runtime Persistence:** All 7 domains run on PostgreSQL 16 (`main.py` + `db/repository.py`, `rag/conversation.py`, `audit_store.py`, `audit_service.py`, `registration_store.py`, `whatsapp_linking.py`, `whatsapp_questionnaire.py`).

---

## 3. Architecture Before and After

- **Before Stage 2.14:**
  - `backend/db/database.py` hard-assumed direct PostgreSQL connections (`options="-c statement_timeout=..."` in `connect_args`), had no `sslmode`/`sslrootcert` support, no `prepare_threshold` handling for PgBouncer/Supavisor transaction poolers, no `pool_recycle`, and no startup config validation or URL password masking.
  - `backend/alembic/env.py` read only `DATABASE_URL` with no separate `MIGRATION_DATABASE_URL` (needed when runtime uses port `6543` transaction pooler and migrations use port `5432` direct session).
  - `0003_stage2_13_closure_hardening.py` failed on a brand-new empty database because `0002` ran `Base.metadata.create_all` with `uq_rag_conv_user_id` already in `models.py`.
- **After Stage 2.14:**
  - Centralised `db/database.py` supports `direct` and `transaction_pooler` (`auto`-detected on `:6543/`, `pooler.supabase.com`, or `pgbouncer=true`), sets `prepare_threshold=None` and `SET LOCAL statement_timeout` in `transaction_pooler` mode, configures `sslmode` (`require` default for Supabase/pooler, `prefer` local), `pool_recycle=1800`, `pool_pre_ping=True`, `validate_database_config()`, and `mask_database_url()`.
  - `alembic/env.py` uses `MIGRATION_DATABASE_URL` (falling back to `DATABASE_URL`) with SSL/timeout `connect_args` and `NullPool`.
  - `0003_stage2_13_closure_hardening.py` guards `uq_rag_conv_user_id` and `fk_rag_msg_user_conv` idempotently so `<base> -> 0001 -> 0002 -> 0003` succeeds cleanly on brand-new empty databases.

---

## 4. Files Inspected & Modified

- **Inspected:** `backend/db/database.py`, `backend/alembic/env.py`, `backend/alembic/versions/0001..0003*.py`, `backend/main.py`, `docker-compose.yml`, `.env.example`, `git status`.
- **Modified / Added:**
  - [database.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/db/database.py)
  - [env.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/alembic/env.py)
  - [0003_stage2_13_closure_hardening.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/alembic/versions/0003_stage2_13_closure_hardening.py)
  - [main.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/main.py)
  - [docker-compose.yml](file:///d:/ISense-Local/ISense/Bis_model3/docker-compose.yml)
  - [.env.example](file:///d:/ISense-Local/ISense/Bis_model3/.env.example)
  - [test_stage2_14_managed_postgres.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/tests/test_stage2_14_managed_postgres.py)

---

## 5. Database Configuration & Managed PostgreSQL Compatibility

| Variable | Default (Local) | Managed / Supabase Production Guidance |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://isense:***@postgres:5432/isense` | Transaction pooler URL (`:6543`) |
| `MIGRATION_DATABASE_URL` | *(empty; falls back to `DATABASE_URL`)* | Direct session URL (`:5432`) for Alembic DDL |
| `DB_CONNECTION_MODE` | `auto` | `auto` or `transaction_pooler` |
| `DB_SSL_MODE` | `prefer` | `require` or `verify-full` |
| `DB_SSL_ROOT_CERT` | *(empty)* | Path to Supabase CA bundle when using `verify-full` |
| `DB_PREPARE_THRESHOLD` | *(auto: `5` direct, `None` pooler)* | `None` on transaction poolers |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `10` / `20` | Sized per backend worker vs pooler limits |
| `DB_POOL_RECYCLE_SECONDS` | `1800` | `900`–`1800` |
| `DB_POOL_TIMEOUT_SECONDS` | `10` | `10` |
| `DB_CONNECT_TIMEOUT_SECONDS` | `5` | `5`–`10` |
| `DB_STATEMENT_TIMEOUT_MS` | `15000` | `15000` (`SET LOCAL` in pooler mode) |
| `DB_REQUIRE_DATABASE_URL` | `false` | `true` in production |

- **Managed PG Role Prerequisite:** `0002` and `0003` create `isense_app` and `isense_archiver` with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS` (valid under Supabase's default `postgres` role which has `CREATEROLE`). If using a restricted migration role without `CREATEROLE`, pre-create both roles before running `alembic upgrade head`.

---

## 6. RLS, Security, Connection & Transaction Reliability

- **RLS & Security:** All `47` application tables retain `RLS` and `FORCE RLS` (`188` policies); transaction-local `set_config(..., true)` ensures pooled connections never leak tenant GUCs (`pooled_reuse_isolated: True`).
- **Connection & Transaction Reliability (`test_stage2_14_managed_postgres.py`, `4/4 PASSED`):**
  - `test_database_url_masking_and_config_validation`: masks passwords in `mask_database_url()`, rejects invalid `DB_SSL_MODE` / `DB_CONNECTION_MODE` / `DB_POOL_SIZE`, fails clearly when `require_url=True` and `DATABASE_URL` is missing.
  - `test_managed_pooler_detection_and_prepare_threshold`: detects `:6543/` / `pooler.supabase.com` -> `transaction_pooler`, `sslMode="require"`, `prepareThreshold=None`.
  - `test_transaction_pooler_mode_live_pg_and_rollback`: verifies `SET LOCAL statement_timeout`, rollback on exception, and recovery.
  - `test_connection_pool_exhaustion_and_recovery`: verifies `SATimeoutError` under `pool_size=1, max_overflow=0, pool_timeout=1` and immediate recovery after release.

---

## 7. Alembic, Backup/Restore & Complete Test Results

- **Disposable Alembic Upgrade/Downgrade/Upgrade (`isense_s214_alembic_verify`):**
  - `alembic upgrade head` -> `alembic downgrade 0001_initial_schema` -> `alembic upgrade head` -> `0003_stage2_13_closure_hardening (head)` (`48` tables, `47` RLS, `47` FORCE RLS, `188` policies); disposable DB dropped.
- **Full Backend Test Suite (against disposable `isense_pytest_db`, subsequently dropped):**
  - Command: `docker exec isense_rag_backend python -m pytest tests/ -q --tb=short`
  - Result: **`267 passed, 1 warning in 267.64s (0:04:27)`**, `exit 0`.
- **Frontend Production Build (`npm run build`):**
  - Result: **`✓ built in 3.82s`**, `exit 0`.
- **HTTP Health & Readiness:**
  - `GET http://localhost:8080/` → `200`; `GET http://localhost:8080/api/ready` → `200` (`ready`).
- **Backup & Restore Runbook:**
  - Backup: `pg_dump -U <user> -d <db> -Fc -f backup.dump` + `pg_restore --list backup.dump`.
  - Restore into target: `pg_restore -U <user> -d <target_db> --no-owner --role=<user> backup.dump`, followed by `alembic current`, `SELECT count(*) FROM pg_tables WHERE rowsecurity`, and `PostgresRepository.verify_hash_chain()`.

---

## 8. Known Limitations & Outstanding Production Prerequisites

1. **Live Supabase Connection (Out of Scope Locally):** Stage 2.14 was verified locally against PostgreSQL 16 (including simulated `transaction_pooler` mode); live connectivity, latency, and SSL certificate verification (`verify-full`) against the target Supabase project remain pending until production provisioning.
2. **Statutory Retention Approval:** `audit_service.py` retains `dry_run=True` (`PENDING_VERIFICATION`) awaiting formal legal/compliance approval.
3. **Legacy Historical Exceptions (Stage 2.13):** `4` unrecoverable `APP-001` upload files (`MISSING_ON_DISK`) and `12` unreferenced historical test upload files remain preserved.

**Final Acceptance Decision:** **`CONDITIONALLY COMPLETE`**
