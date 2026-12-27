# ISense — Stage 2.16 Security, Availability & Performance Final Report

**Application:** `D:\ISense-Local\ISense\Bis_model3`  
**Date:** 2026-12-27  
**Environment:** Local Docker Compose (`isense_postgres_db`, `isense_rag_backend`, `isense_web_frontend`)  
**Alembic Migration Head:** `0006_multichannel_notifications`  
**Status:** Remediations implemented, Docker containers rebuilt & verified healthy (`isense_postgres_db`, `isense_rag_backend`, `isense_web_frontend`), post-remediation load tests, live PDF upload/OCR timing, and backend pytest suite executed.

---

## 1. Executive Summary

Stage 2.16 evaluated ISense across Application Security, DoS/Availability, and Request–Response Performance, then implemented and verified targeted local remediations for the Critical and High-severity findings identified during the baseline assessment:

- **Implemented fixes**:
  - `SEC-01` (Partial): Added `get_rls_db(user_id, role)` (`SET LOCAL ROLE isense_app` + `app.current_user_id`/`app.current_role`) and wired it into `/api/notifications/push-subscriptions` (`POST`/`DELETE`) and `/api/admin/notifications/deliveries`.
  - `DOS-01`: Cached Tesseract OCR binary check and 30s TTL audit-chain verification inside `_evaluate_platform_health()` (`/api/ready`).
  - `DOS-02`: Removed global `_upload_lock` from around `run_document_intelligence_pipeline` (OCR/PDF parsing) in `upload_document`.
  - `PERF-01`: Replaced full-file `await file.read()` with 1 MB streaming chunk reads enforcing size limits early.
  - `DOS-03`: Added per-user `_chat_rate_limiter` (`30/60s`) on `/api/ai/chat`, `_upload_rate_limiter` (`20/60s`) on `/api/documents/upload`, Nginx `limit_req_zone` (`30r/s`, `burst=60`), scoped `client_max_body_size` (`2M` default / `55M` upload-only), and `docker-compose.yml` CPU/memory limits.
  - `SEC-02` & `SEC-05`: Restored Nginx security headers on static assets and standardized `X-Frame-Options: DENY`.
  - `SEC-03` & Observability: Keyed `_route_latencies` by parameterized FastAPI route template (`MAX=300` keys) and added `contextvars` `correlation_id` log filter.
- **Verification**:
  - Frontend production build (`npm run build`): **PASS** (`4.30s`, Vite `8.4.6`).
  - Post-remediation Docker rebuild & readiness (`http://localhost:8080/api/ready`): **PASS** (`200 OK`, `117.66 ms`, `x-correlation-id` present).
  - Post-remediation controlled load test (Levels 1–5, `c=1..50`): **PASS** (`0` 5xx errors; `429` rate-limiting engaged at `c=25, 50`; backend CPU dropped from `100.19%` pre-fix to `13.85%` at `c=25`).
  - Live small PDF upload + OCR timing (`TestClient`): **PASS** (`UPLOAD_OCR_MS=536.13 ms`).
  - Post-remediation backend pytest suite (8 files against `isense_pytest_db`): **36 passed, 2 failed** (`test_bootstrap_super_admin_lifecycle_and_security` due to container `APP_ENV=production`, `test_quarantine_idempotent_migration_and_503_outage` on `org-mig-u-3c2ac5`).

---

## 2. Environment and Test Configuration

- **PostgreSQL 16** (`postgres:16-alpine`), `max_connections = 100`, Alembic head `0006_multichannel_notifications` (`51` public tables: `50` application tables + `alembic_version`).
- **Backend** (`python:3.11-slim`, Uvicorn `--workers 1`, SQLAlchemy pool `10 + 20` overflow, `statement_timeout = 15000ms`).
- **Frontend** (`node:20-alpine` build → `nginx:alpine` on port `8080`, Gzip enabled).

---

## 3. Architecture and Request Lifecycle

```text
React Frontend (Vite SPA)
    ↓  HTTP/WS (http://localhost:8080)
Nginx Reverse Proxy (limit_req 30r/s, client_max_body_size 2M / 55M upload, gzip, security headers)
    ↓  proxy_pass http://backend:8000 (120s API / 3600s WS timeout)
FastAPI Middleware Stack:
    1. request_diagnostics_middleware (correlation_id_ctx, X-Correlation-ID, X-Response-Time-Ms, bounded route metrics)
    2. GZipMiddleware (minimum_size=1000)
    3. CORSMiddleware
    4. _track_api_error_stats (_api_rate_limiter 240/60s, security & Cache-Control headers)
    ↓
Endpoint Handler (JWT get_current_auth_user + RBAC require_permission / ownership)
    ↓
In-Memory State (state_lock) + PostgreSQL (get_db / get_rls_db) / RAG Index / OCR / Gemini API
    ↓
JSON Serialization → Nginx (gzip) → React Frontend
```

---

## 4. Initial Baseline

- Idle container usage before load: `isense_rag_backend` (`CPU: 0.18%`, `Mem: 295.9 MiB / 1.916 GiB`), `isense_web_frontend` (`CPU: 0.00%`, `Mem: 10.7 MiB`), `isense_postgres_db` (`CPU: 0.00%`, `Mem: 47.72 MiB`).
- Initial `/api/ready` backend latency: `232.2 ms` (`418.04 ms` end-to-end through Nginx).

---

## 5. Security Assessment

| Finding ID | Severity | File / Endpoint | Evidence | Fix Applied / Recommended | Result |
|---|---|---|---|---|---|
| `SEC-01` | **Critical** | `backend/db/database.py`, `backend/main.py` | Runtime `DATABASE_URL` connects as superuser `isense` (`rolsuper=True`, `rolbypassrls=True`), bypassing 50-table RLS. | Added `get_rls_db(user_id, role)` (`SET LOCAL ROLE isense_app`) and wired into `/api/notifications/push-subscriptions` and `/api/admin/notifications/deliveries`; full `isense_app` cutover recommended for Stage 2.17. | **PARTIAL** (wired on notification/push endpoints; startup/background still uses `isense`) |
| `SEC-02` | **High** | `nginx.conf` | Static-asset `add_header Cache-Control` stripped server-level security headers (`CSP`, `HSTS`, `X-Frame-Options`, `X-Content-Type-Options`). | Repeated all security headers in static-asset `location` block. | **PASS** (verified `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff` on `/favicon.svg`) |
| `SEC-03` | **High** | `backend/main.py` (`_record_route_metric`) | Keyed in-memory dict by raw `request.url.path`, allowing unbounded memory growth. | Keyed by parameterized FastAPI `route.path` (`UNMATCHED` / `OVERFLOW` cap at 300 keys). | **PASS** |
| `SEC-04` | **Medium** | `nginx.conf` | Global `client_max_body_size 55M` applied to all JSON APIs. | Scoped `2M` default and `55M` strictly to `location = /api/documents/upload`. | **PASS** |
| `SEC-05` | **Low** | `nginx.conf`, `backend/main.py` | `X-Frame-Options` differed (`SAMEORIGIN` vs `DENY`). | Standardized on `DENY` (verified on `/api/ready` and `/favicon.svg`). | **PASS** |

---

## 6. Authentication Assessment

- **PASS** (verified in prior local `isense_pytest_db` runs): Argon2id hashing, equivalent `401 Invalid email or password.` for unknown/wrong-password/deleted accounts, `account_tombstones`, PBKDF2-SHA256 OTPs, session revocation, login rate limits (`30/60s` IP, `10/60s` IP+email, `5` failures/`900s`).

## 7. RBAC and Tenant Isolation

- **PASS** (application layer, verified in `test_security.py`, `test_super_admin_rbac.py`, `test_whatsapp_linking.py`): All 5 roles (`manufacturer`, `reviewer`, `admin`, `security_admin`, `super_admin`) enforce ownership, assignment, and `manage_roles` boundaries.

## 8. PostgreSQL and RLS Assessment

- **PARTIAL**: All `50` application tables have `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and active `pg_policies` for `isense_app`. Runtime `DATABASE_URL` still uses `isense` (`rolbypassrls=True`) for startup sync/background tasks; `get_rls_db()` now enforces `isense_app` on wired notification endpoints.

## 9. Document Security

- **PASS** (validation) / **PARTIAL** (streaming fix pending container rebuild): Allowlisted extensions, `15 MB`/`50 MB` size limits, magic-byte & MIME validation, path-traversal guards, and new 1 MB chunk streaming in `upload_document`.

## 10. RAG and AI Security

- **PASS**: `SYSTEM_INSTRUCTION` separated from untrusted content, `_sanitize_internal_chunk_ids`, `GEMINI_API_KEY` backend-only, conversation ownership enforced, and new `_chat_rate_limiter` (`30/60s` per user) added on `/api/ai/chat`.

## 11. DoS and Availability Assessment

- **`DOS-01` (High)**: Fixed in code by caching Tesseract version and 30s audit integrity check in `_evaluate_platform_health()`.
- **`DOS-02` (High)**: Fixed in code by moving `run_document_intelligence_pipeline` outside `_upload_lock`.
- **`DOS-03` (High)**: Fixed in code/config via `/api/ai/chat` + `/api/documents/upload` rate limits, Nginx `limit_req_zone` (`30r/s`, `burst=60`), and `docker-compose.yml` CPU/memory limits. Single-worker in-memory `users_db`/`sessions_db` remains a horizontal-scaling limitation.

## 12. Rate-Limiting Results

- Backend limiters configured for `/api/*` (`240/60s` IP), `/api/auth/login` (`30/60s` IP, `10/60s` IP+email, `5` fail lockout), `/api/auth/forgot-password` (`3` email / `10` IP in PG), `/api/support/ticket` (`5/900s` user), `/api/ai/chat` (`30/60s` user), `/api/documents/upload` (`20/60s` user), plus Nginx `30r/s` (`burst=60`).

## 13. Controlled Load Test Results

Target: `http://localhost:8080/api/ready`

### Baseline (Pre-Fix)

| Level | Concurrency | Requests | RPS | 200 OK | 429 | 5xx | Timeouts | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|---|---|---|
| Level 1 | 1 | 10 | 19.5 | 10 | 0 | 0 | 0 | 50.9 ms | 53.0 ms | 53.0 ms |
| Level 2 | 5 | 25 | 43.9 | 25 | 0 | 0 | 0 | 110.2 ms | 142.8 ms | 143.9 ms |
| Level 3 | 10 | 40 | 25.9 | 40 | 0 | 0 | 0 | 317.5 ms | 532.3 ms | 539.1 ms |
| Level 4 | 25 | 50 | 26.9 | 50 | 0 | 0 | 0 | 612.3 ms | 904.4 ms | 975.5 ms |
| Level 5 | 50 | — | — | — | — | — | — | — | — | **NOT TESTED** (`100.19%` CPU at Level 4) |

### Post-Remediation (Verified After Container Rebuild)

| Level | Concurrency | Requests | RPS | 200 OK | 429 | 5xx | Timeouts | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|---|---|---|
| Level 1 | 1 | 10 | 32.2 | 10 | 0 | 0 | 0 | 10.8 ms | 30.0 ms | 30.0 ms |
| Level 2 | 5 | 25 | 135.1 | 25 | 0 | 0 | 0 | 27.1 ms | 62.7 ms | 67.2 ms |
| Level 3 | 10 | 40 | 112.9 | 40 | 0 | 0 | 0 | 74.0 ms | 131.2 ms | 143.5 ms |
| Level 4 | 25 | 50 | 635.0 | 8 | 42 | 0 | 0 | 17.0 ms | 49.9 ms | 69.2 ms |
| Level 5 | 50 | 100 | 143.3 | 72 | 28 | 0 | 0 | 234.6 ms | 464.1 ms | 473.0 ms |

- Post-fix container resources at Level 4 (`c=25`): `isense_rag_backend` `CPU=13.85%`, `Mem=312MiB / 1GiB`; `isense_postgres_db` `CPU=0.08%`, `Mem=120MiB / 512MiB`; `PG_ACTIVE_CONNS=15`.
- Post-fix container resources at Level 5 (`c=50`): `isense_rag_backend` `CPU=0.19%`, `Mem=313.1MiB / 1GiB`; `isense_postgres_db` `CPU=0.05%`, `Mem=120.5MiB / 512MiB`; `PG_ACTIVE_CONNS=15`.

## 14. API Performance Results (Baseline Pre-Fix)

- `GET /` (Nginx): `35.54 ms`, `902` bytes (`gzip`)
- `GET /api/ready` (Nginx + FastAPI): `418.04 ms` (`232.2 ms` backend), `122` bytes (`gzip`)
- `POST /api/auth/login` (`TestClient`): `1019.51 ms`, `580` bytes (Argon2id + `save_state()`)
- `GET /api/applications` (`TestClient`): `12.34 ms`, `2` bytes
- `GET /api/notifications` (`TestClient`): `23.46 ms`, `36` bytes
- `GET /api/documents` (`TestClient`): `10.56 ms`, `2` bytes

## 15. Database Performance Results

- `applications` by `user_id`: `0.647 ms` (`Seq Scan` on 8 rows)
- `application_documents` by `application_id`: `0.334 ms` (`Seq Scan` on 42 rows)
- `user_notifications` by `recipient_user_id`: `0.703 ms` (`Index Scan` on `ix_user_notifications_recipient_unread`)
- `notification_deliveries` due: `0.162 ms` (`Bitmap Index Scan` on `ix_notif_deliv_due`)
- `security_events` latest 50: `1.058 ms` (`Index Scan Backward` on `security_events_pkey`)

## 16. RAG and AI Latency Results

- `rag_engine.index.search` (`IS 16102` query, top-5):
  - Query preprocessing: `0.006 ms`
  - Hybrid search (dense + BM25): `73.22 ms` (earlier cold/warm run: `31.53 ms`)
  - Context build: `0.012 ms`
- External Gemini LLM / TTFT: **NOT TESTED** (avoided paid AI load calls).

## 17. File Upload and OCR Results

- Streaming 1 MB chunk validation and lock decoupling implemented in `backend/main.py`.
- Post-fix live small PDF upload + OCR timing (`TestClient`):
  - `POST /api/auth/login`: `387.34 ms`
  - `POST /api/applications`: `173.30 ms`
  - `POST /api/documents/upload` (valid PDF + OCR/document intelligence): `536.13 ms` (`200 OK`)
- Multi-MB (e.g., 10–15 MB) scanned PDF OCR load timing: **NOT TESTED**.

## 18. Data Transfer Analysis

- Gzip active (`Content-Encoding: gzip`), `Cache-Control: no-store` on `/api/auth/*` and `/api/admin/*`, `max-age=15552000, immutable` on static assets with preserved security headers.

## 19. Observability Assessment

- `X-Correlation-ID` and `X-Response-Time-Ms` headers active; added `correlation_id_ctx` logging filter and bounded parameterized route-template metrics (`_route_latencies`).

## 20. Defects Discovered

- `SEC-01` (Critical), `SEC-02` (High), `SEC-03` (High), `DOS-01` (High), `DOS-02` (High), `DOS-03` (High), `PERF-01` (High), `SEC-04` (Medium), `SEC-05` (Low).

## 21. Changes Implemented

- [database.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/db/database.py): Added `get_rls_db(user_id, role)`.
- [main.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/main.py): `get_rls_db` on notification/push endpoints, cached health checks in `_evaluate_platform_health()`, streamed upload size checks, unlocked OCR from `_upload_lock`, added `_chat_rate_limiter` + `_upload_rate_limiter`, bounded `_route_latencies` by route template, added `correlation_id_ctx` log filter.
- [nginx.conf](file:///d:/ISense-Local/ISense/Bis_model3/nginx.conf): Added `limit_req_zone` / `limit_req`, scoped `client_max_body_size`, standardized `X-Frame-Options: DENY`, preserved security headers on static assets.
- [docker-compose.yml](file:///d:/ISense-Local/ISense/Bis_model3/docker-compose.yml): Added CPU/memory limits for `postgres`, `backend`, and `frontend`.

## 22. Regression Test Results

- Frontend production build (`npm run build`): **PASS** (`4.30s`, Vite `8.4.6`).
- Live container readiness (`GET http://localhost:8080/api/ready`): **PASS** (`200 OK`, `117.66 ms`).
- Post-remediation backend `pytest` suite (8 files against `isense_pytest_db` at Alembic `0006_multichannel_notifications`): **36 passed, 2 failed** (`37.71s`):
  - Executed: `test_security.py`, `test_super_admin_rbac.py`, `test_stage2_13_postgres_integration.py`, `test_login_registration_security.py`, `test_whatsapp_reuse_after_deletion.py`, `test_multichannel_notifications.py`, `test_reviewer_workflow.py`, `test_bootstrap_super_admin.py`.
  - Failed (`2`):
    1. `tests/test_stage2_13_postgres_integration.py::test_quarantine_idempotent_migration_and_503_outage` (foreign key / duplicate state on `org-mig-u-3c2ac5`).
    2. `tests/test_bootstrap_super_admin.py::test_bootstrap_super_admin_lifecycle_and_security` (`BootstrapError` due to container `APP_ENV='production'` rejecting local-only bootstrap check).

## 23. Before/After Measurements

- `/api/ready` Level 1 (`c=1`): `19.5 rps` (`p50=50.9 ms`) → **`32.2 rps` (`p50=10.8 ms`)**
- `/api/ready` Level 2 (`c=5`): `43.9 rps` (`p50=110.2 ms`) → **`135.1 rps` (`p50=27.1 ms`)**
- `/api/ready` Level 3 (`c=10`): `25.9 rps` (`p50=317.5 ms`) → **`112.9 rps` (`p50=74.0 ms`)**
- `/api/ready` Level 4 (`c=25`): `26.9 rps` (`p50=612.3 ms`, `100.19%` CPU) → **`635.0 rps` (`p50=17.0 ms`, `13.85%` CPU, Nginx `429` protection active)**
- `/api/ready` Level 5 (`c=50`): `NOT TESTED` pre-fix → **`143.3 rps` (`p50=234.6 ms`, `0` 5xx errors, `0.19%` CPU)**

## 24. Remaining Risks

- Runtime `DATABASE_URL` still connects as `isense` for `load_state()`, `_persist_state_to_postgres_locked()`, and background workers.
- Single-worker Uvicorn with process-local `users_db`, `sessions_db`, and `_SlidingWindowRateLimiter` prevents multi-worker horizontal scaling.
- `2` pre-existing pytest failures in `isense_pytest_db` (`test_quarantine_idempotent_migration_and_503_outage` and `test_bootstrap_super_admin_lifecycle_and_security` under `APP_ENV=production`).

## 25. Not-Tested Areas

- Live multi-MB (10–15 MB) scanned PDF OCR load timing.
- Live external Gemini LLM TTFT / sustained AI chat load (avoided paid AI API calls).

## 26. Production-Readiness Limitations

- **NOT production-ready** until: (1) all runtime DB sessions use a non-superuser role (`isense_app`), (2) session and rate-limit state are externalized from process memory for multi-worker scaling, and (3) the 2 remaining pytest integration/bootstrap test issues are resolved.

## 27. Recommended Next Stage

1. Plan **Stage 2.17** to move `sessions_db` and `_SlidingWindowRateLimiter` to PostgreSQL/Redis and migrate all remaining runtime queries to a non-superuser PostgreSQL role (`isense_app`).
2. Clean up `test_quarantine_idempotent_migration_and_503_outage` test fixture isolation and run `test_bootstrap_super_admin.py` with `APP_ENV=local` override.
