# ISense — Stage 2.16 Integrated Security, Availability & Performance Audit

**Application:** `D:\ISense-Local\ISense\Bis_model3`  
**Audit Date:** 2026-12-27  
**Environment:** Local Docker Compose (`isense_postgres_db`, `isense_rag_backend`, `isense_web_frontend` at `http://localhost:8080/`)  
**Alembic Migration Head:** `0006_multichannel_notifications`  
**Mode:** Read-only audit, baseline inspection, and controlled local testing (no application code modified).

---

## Executive Summary Table

| Area | Result | Critical Findings | High Findings | Status |
|---|---|---|---|---|
| **Security** | PARTIAL | 1 | 2 | Needs Stage 2.17 hardening |
| **DoS / Availability** | PARTIAL | 0 | 3 | Needs Stage 2.17 hardening |
| **Request / Response** | PASS (with gaps) | 0 | 1 | Needs Stage 2.17 optimization |
| **Performance** | PARTIAL | 0 | 2 | Needs Stage 2.17 optimization |
| **Observability** | PARTIAL | 0 | 0 | Needs correlation-ID & key-bound metrics |

---

## 1. Executive Summary

ISense has strong application-layer security controls across authentication (Argon2id hashing, sliding-window rate limits, account-deletion tombstones), RBAC (`manufacturer`, `reviewer`, `admin`, `security_admin`, `super_admin`), upload validation (extension, size, magic-byte/MIME checks, path-traversal protection), and PostgreSQL schema design (50 application tables with `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and policies).

However, this Stage 2.16 assessment identified **1 Critical** and **8 High-severity** architectural, availability, and performance risks in the running local stack:

1. **CRITICAL (`SEC-01`)**: PostgreSQL runtime connections execute as the **`isense` superuser role (`rolsuper = True`, `rolbypassrls = True`)** without switching to `isense_app` (`SET LOCAL ROLE isense_app`), which **completely bypasses all 50-table PostgreSQL RLS policies at runtime**.
2. **HIGH (`DOS-01`)**: Unauthenticated `GET /api/ready` runs `_evaluate_platform_health()`, which spawns a `tesseract --version` subprocess and verifies the audit chain synchronously on every request, saturating `isense_rag_backend` CPU to **100.19%** under 25 concurrent requests.
3. **HIGH (`DOS-02`)**: `upload_document` holds a single global `threading.Lock` (`_upload_lock`) across `await asyncio.to_thread(run_document_intelligence_pipeline, ...)`, serializing OCR and PDF parsing across all users.
4. **HIGH (`DOS-03`)**: `uvicorn` runs with `--workers 1`, and rate limiters (`_SlidingWindowRateLimiter`), sessions (`sessions_db`), and state (`users_db`, `applications_db`, `documents_db`) are process-local in-memory structures; additionally, Nginx defines **no** `limit_req_zone` or `limit_conn_zone`, and `/api/chat` and `/api/documents/upload` lack dedicated expensive-endpoint rate limits.
5. **HIGH (`PERF-01`)**: `upload_document` calls `await file.read()` into memory (up to Nginx's 55 MB `client_max_body_size`) before validating the 15 MB non-video limit.
6. **HIGH (`SEC-02`)**: `nginx.conf` uses `add_header Cache-Control ...` inside the static-asset `location` block, which overrides server-level security headers (`X-Frame-Options`, `X-Content-Type-Options`, `CSP`, `HSTS`) on static `.js`/`.css`/image responses per Nginx inheritance rules.
7. **HIGH (`SEC-03`)**: `_record_route_metric` keys `_route_latencies` and `_route_errors` by raw `request.url.path` instead of the parameterized FastAPI route template, allowing unbounded memory growth from arbitrary 404 or dynamic-ID paths.

---

## 2. Environment and Test Configuration

- **Containers**:
  - `isense_postgres_db` (`postgres:16-alpine`, healthy, port `5432`, `max_connections = 100`)
  - `isense_rag_backend` (`python:3.11-slim`, `uvicorn main:app --workers 1`, healthy, idle `CPU: 0.18%`, `Mem: 295.9 MiB / 1.916 GiB`)
  - `isense_web_frontend` (`nginx:alpine`, port `8080`, idle `CPU: 0.00%`, `Mem: 10.7 MiB / 1.916 GiB`)
- **Database**: PostgreSQL 16 at Alembic revision `0006_multichannel_notifications` (`51` public tables: `50` application tables + `alembic_version`).
- **Resource Limits**: No `cpus` or `mem_limit` set in `docker-compose.yml` (all containers share the `1.916 GiB` Docker VM memory pool).

---

## 3. Existing Architecture

- **Frontend**: React + TypeScript + Vite SPA served by Nginx (`nginx.conf`), connecting via `/api/` HTTP proxy and `/ws/live` WebSocket proxy.
- **Backend**: FastAPI (`backend/main.py`, ~9,000 lines) running single-worker Uvicorn with `GZipMiddleware(minimum_size=1000)`, `request_diagnostics_middleware`, `_track_api_error_stats`, and `CORSMiddleware`.
- **Persistence**: Hybrid in-memory (`users_db`, `applications_db`, `requirements_db`, `documents_db`, `sessions_db`) backed by PostgreSQL (`db/database.py`, `db/models.py`, `db/repository.py`) with `DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=20`, `DB_POOL_TIMEOUT_SECONDS=10`, `DB_STATEMENT_TIMEOUT_MS=15000`.
- **RAG & Document Intelligence**: `BISRAGEngine` (`backend/rag/engine.py`, `index.py`, `conversation.py`), `document_intelligence.py` (PyPDF + Tesseract OCR), and `google-genai` (`gemini-2.5-flash`).

---

## 4. Application Security Findings

| Finding ID | Severity | Component | Evidence |
|---|---|---|---|
| `SEC-01` | **Critical** | `backend/db/database.py`, `docker-compose.yml` | Runtime `DATABASE_URL` connects as `isense` (`rolsuper=True`, `rolbypassrls=True`); `get_db()` never executes `SET LOCAL ROLE isense_app`, bypassing all 50-table RLS policies at runtime. |
| `SEC-02` | **High** | `nginx.conf` (lines 74–78) | `location ~* \.(?:ico\|css\|js\|...)$` defines `add_header Cache-Control ...`, silently dropping all server-level security headers (`CSP`, `HSTS`, `X-Frame-Options`, `X-Content-Type-Options`) on static assets. |
| `SEC-03` | **High** | `backend/main.py` (`_record_route_metric`, line 211) | `route_key = f"{request.method} {request.url.path}"` keys in-memory dicts by raw URL path instead of route template, permitting unbounded memory growth via distinct paths/404s. |
| `SEC-04` | **Medium** | `nginx.conf` (line 5) | `client_max_body_size 55M;` applies globally to all `/api/` routes (including JSON auth/chat endpoints) rather than only `/api/documents/upload`. |
| `SEC-05` | **Low** | `nginx.conf` & `backend/main.py` | Nginx sets `X-Frame-Options: SAMEORIGIN` while FastAPI sets `DENY`, producing conflicting/overridden header policy. |

---

## 5. Authentication Assessment

- **Verified PASS** (backed by Stage 2.15/2.16 automated suite `test_login_registration_security.py`, `test_unified_registration.py`, `test_password_reset.py`, `test_account_deletion.py`, `test_whatsapp_reuse_after_deletion.py`):
  - **Password Hashing**: Argon2id (`argon2-cffi`) with automatic upgrade from legacy hashes (`is_legacy_password_hash`).
  - **Anti-Enumeration**: Unknown email, wrong password, and deleted accounts all return identical `401 {"detail": "Invalid email or password."}` with no JWT/session created.
  - **Rate Limiting & Lockout**: `_login_rate_limiter` (`30/60s` per IP, `10/60s` per IP+email) and `_failed_login_tracker` (`5` failures/`900s` → `429`).
  - **Session & JWT Security**: JWT bound to `jti` stored in `sessions_db` and PostgreSQL `user_sessions`; revoked/deleted sessions return `401`.
  - **Account Deletion & Tombstones**: `account_tombstones` prevent backup reactivation; deleted user operational rows are purged while audit chains and tombstones remain intact.
  - **OTP Security**: Salted PBKDF2-SHA256 (`100,000` iterations), `10`-minute TTL, `5`-attempt lockout, `60`-second resend cooldown, constant-time `hmac.compare_digest`.

---

## 6. Authorisation and Tenant Isolation Assessment

- **Verified PASS** (`test_security.py`, `test_super_admin_rbac.py`, `test_stage2_10_settings_security.py`, `test_multichannel_notifications.py`):
  - **Roles**: `manufacturer`, `reviewer`, `admin`, `security_admin`, `super_admin` defined in `backend/admin_operations.py` (`ROLE_PERMISSIONS`).
  - **Cross-Tenant & RBAC Enforcement**:
    - Application-level ownership (`require_application_access`) and reviewer assignment checks block cross-manufacturer access, unassigned reviewer access, and manufacturer access to admin APIs (`403`).
    - `admin` lacks `manage_roles` (reserved for `security_admin` and `super_admin`).
    - Public registration strictly creates `manufacturer` (`403`/`ignored` on role injection).
    - RAG `ConversationStore` binds `conversation_id` to `user_id` (`rag/conversation.py:646-660`).
  - **Residual Risk (`SEC-01`)**: Enforcement currently depends on Python application-layer checks because PostgreSQL runtime queries run as superuser `isense` (`rolbypassrls=True`).

---

## 7. PostgreSQL / RLS Assessment

Inspected live `isense_postgres_db` catalog (`pg_roles`, `pg_class`, `pg_policies`):
- **Tables**: `51` public tables (`50` application tables + `alembic_version`).
- **RLS Coverage**: All `50` application tables have `relrowsecurity = true`, `relforcerowsecurity = true`, and active `pg_policies`.
- **Database Roles**:
  - `isense`: `rolsuper=True, rolbypassrls=True, rolcreaterole=True, rolcreatedb=True` (**used by runtime `DATABASE_URL`** — **Critical `SEC-01`**).
  - `isense_app`: `rolsuper=False, rolbypassrls=False` (non-superuser application role, verified in `test_stage2_13_postgres_integration.py` via `SET LOCAL ROLE isense_app`, but **not** invoked automatically by `db/database.py:get_db()`).
  - `isense_archiver`: `rolsuper=False, rolbypassrls=False`.
- **Connection Mode**: In `direct` mode (`db/database.py:210`), `SET LOCAL statement_timeout` is only emitted when `_active_connection_mode == "transaction_pooler"`, relying on `options` startup parameter in `direct` mode.

---

## 8. Document Security Assessment

- **Verified Controls (`backend/main.py:4128, 4341-4386`)**:
  - Allowlisted extensions: `{.pdf, .docx, .doc, .xlsx, .xls, .png, .jpg, .jpeg, .webp, .mp4, .mov, .webm}`.
  - Size caps: `15 MB` non-video, `50 MB` video.
  - Content validation (`_validate_upload_content`): validates file signatures/magic bytes and MIME consistency.
  - Filename sanitization & path-traversal defense: `os.path.basename`, regex sanitization, `os.path.realpath` prefix verification on upload and download.
  - **Defect (`PERF-01`)**: `content_bytes = await file.read()` reads the entire uploaded payload into memory before checking `size_limit`.

---

## 9. RAG and AI Security Assessment

- **Retrieval & Prompt Safety (`backend/rag/engine.py`, `conversation.py`, `llm_provider.py`)**:
  - `SYSTEM_INSTRUCTION` is passed via Gemini's `system_instruction` parameter (`llm_provider.py:199`), separated from user messages and retrieved chunks.
  - `_sanitize_internal_chunk_ids` strips internal chunk IDs from final responses.
  - `GEMINI_API_KEY` is read exclusively in backend environment (`docker-compose.yml`), never exposed to the React frontend.
  - `ProductAutocomplete` includes per-user rate limiting (`60/min`, `rag/product_autocomplete.py:178`).
  - **Gap (`DOS-03`)**: Main `/api/chat` RAG+LLM endpoint relies only on the global `240/60s` IP rate limiter without a dedicated per-user AI/LLM rate limit or token/concurrency quota.

---

## 10. DoS and Availability Assessment

1. **`DOS-01` (High) — Expensive Unauthenticated `/api/ready`**:
   - `_evaluate_platform_health()` executes `pytesseract.get_tesseract_version()` (spawning a subprocess) and `central_audit_service.verify_integrity()` on every `/api/ready` call (`232.2 ms` backend latency at concurrency 1; `100.19%` CPU at concurrency 25).
2. **`DOS-02` (High) — Global `_upload_lock` Around OCR/Document Pipeline**:
   - `with _upload_lock:` in `upload_document` (`main.py:4382-4465`) wraps `run_document_intelligence_pipeline(...)`, blocking all other users' uploads while one PDF/image undergoes OCR.
3. **`DOS-03` (High) — Single Worker + In-Memory State + Missing Nginx Rate Limits**:
   - `uvicorn --workers 1`, in-memory `_SlidingWindowRateLimiter`, no Nginx `limit_req_zone`/`limit_conn_zone`, and no container CPU/memory limits in `docker-compose.yml`.

---

## 11. Rate-Limiting Assessment

| Endpoint / Scope | Limiter | Limit | Enforcement |
|---|---|---|---|
| All `/api/*` | `_api_rate_limiter` (`main.py:6187`) | `240 req / 60s` per IP | In-memory (bypasses `testclient` in dev) |
| `POST /api/auth/login` | `_login_rate_limiter`, `_failed_login_tracker` | `30/60s` IP, `10/60s` IP+email, `5` fails/`900s` | In-memory + audit log |
| `POST /api/auth/forgot-password` | DB-backed `RateLimitEvent` | `3` / email, `10` / IP | PostgreSQL |
| `POST /api/support/ticket` | `_support_rate_limiter` (`main.py:3156`) | `5 / 900s` per user | In-memory |
| Product Autocomplete | `ProductAutocomplete.check_rate_limit` | `60 / 60s` per user | In-memory |
| `/api/chat`, `/api/documents/upload`, `/api/ready` | Global `/api/*` only (`240/60s`) | No dedicated per-user AI/OCR limit | Gap (`DOS-03`) |

- **Distributed Note**: In-memory `_SlidingWindowRateLimiter` instances do not share state across multiple workers/replicas.

---

## 12. Controlled Load-Test Results

Target: `http://localhost:8080/api/ready` via Nginx (`Accept-Encoding: gzip`), bounded local concurrency:

| Level | Concurrency | Requests | RPS | 200 OK | 429 | 5xx | Timeouts | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|---|---|---|
| Level 1 | 1 | 10 | 19.5 | 10 | 0 | 0 | 0 | 50.9 ms | 53.0 ms | 53.0 ms |
| Level 2 | 5 | 25 | 43.9 | 25 | 0 | 0 | 0 | 110.2 ms | 142.8 ms | 143.9 ms |
| Level 3 | 10 | 40 | 25.9 | 40 | 0 | 0 | 0 | 317.5 ms | 532.3 ms | 539.1 ms |
| Level 4 | 25 | 50 | 26.9 | 50 | 0 | 0 | 0 | 612.3 ms | 904.4 ms | 975.5 ms |
| Level 5 | 50 | — | — | — | — | — | — | — | — | **NOT TESTED** (stopped at Level 4 because backend CPU reached **100.19%**) |

**Observed Resource Usage at Level 4**:
- `isense_rag_backend`: `CPU: 100.19%`, `Mem: 579.7 MiB / 1.916 GiB`
- `isense_web_frontend`: `CPU: 0.00%`, `Mem: 12.67 MiB / 1.916 GiB`
- `isense_postgres_db`: `CPU: 8.30%`, `Mem: 67.69 MiB / 1.916 GiB`, active connections: `11 / 100`

---

## 13. API Performance Results

Measured single-request end-to-end timings through `http://localhost:8080`:
- `GET /` (Nginx static SPA): `35.54 ms`, `902` bytes (`gzip`)
- `GET /api/ready` (through Nginx + FastAPI): `418.04 ms` total (`232.2 ms` backend `X-Response-Time-Ms`), `122` bytes (`gzip`)
- `GET /api/standards`: `404 Not Found` (`14.89 ms`) — endpoint path is not exposed at `/api/standards`.
- Authenticated `/api/applications`, `/api/documents`, `/api/notifications`, `/api/chat` live end-to-end timings under load: **NOT TESTED** (isolated read-only baseline focused on `/api/ready` + DB `EXPLAIN ANALYZE` + RAG index benchmark to avoid mutating local records or calling paid Gemini APIs).

---

## 14. Database Performance Results

Measured via read-only `EXPLAIN ANALYZE` inside `isense_postgres_db`:

| Query | Plan | Planning Time | Execution Time |
|---|---|---|---|
| `applications` by `user_id` (`LIMIT 20`) | `Seq Scan` (8 rows) + `Sort` | 7.845 ms | **0.647 ms** |
| `application_documents` by `application_id` | `Seq Scan` (42 rows) | 6.844 ms | **0.334 ms** |
| `user_notifications` by `recipient_user_id` (`LIMIT 30`) | `Index Scan` (`ix_user_notifications_recipient_unread`) + `Sort` | 4.428 ms | **0.703 ms** |
| `notification_deliveries` due (`LIMIT 20`) | `Bitmap Index Scan` (`ix_notif_deliv_due`) | 3.465 ms | **0.162 ms** |
| `security_events` latest (`LIMIT 50`) | `Index Scan Backward` (`security_events_pkey`) | 3.579 ms | **1.058 ms** |

---

## 15. RAG / AI Latency Results

- **Hybrid Index Retrieval** (`rag_engine.index.search('LED lamps safety standard IS 16102', top_k=5)`): **`31.53 ms`** (returned 5 chunks with `dense_score`, `bm25_score`, `hybrid_score`, `match_type`).
- **External Gemini LLM Request / TTFT**: **NOT TESTED** in Stage 2.16 to respect the restriction against repeated paid AI API calls during load/audit testing.

---

## 16. File Upload and OCR Performance

- **Architecture Finding (`DOS-02` / `PERF-01`)**:
  - `upload_document` reads the full file into RAM (`await file.read()`), then acquires global `_upload_lock` while executing `run_document_intelligence_pipeline` (including PDF text extraction and Tesseract OCR) in `asyncio.to_thread(...)` before returning HTTP `200/201`.
  - Live timed multi-MB OCR upload benchmark: **NOT TESTED** (inspected in source code to avoid writing test documents to live storage).

---

## 17. Request–Response Lifecycle Diagram

```text
React Frontend (Vite SPA)
    ↓  HTTP/WS (localhost:8080)
Nginx Reverse Proxy (gzip, security headers, 55M body cap, no limit_req)
    ↓  proxy_pass http://backend:8000 (120s API / 3600s WS timeout)
FastAPI Middleware Stack:
    1. request_diagnostics_middleware (X-Correlation-ID, X-Response-Time-Ms)
    2. GZipMiddleware (minimum_size=1000)
    3. CORSMiddleware
    4. _track_api_error_stats (in-memory _api_rate_limiter 240/60s, security/cache headers)
    ↓
Endpoint Handler (JWT get_current_auth_user + RBAC require_permission / ownership)
    ↓
In-Memory State (state_lock) + PostgreSQL (SQLAlchemy pool 10+20 as superuser `isense`)
    OR RAG Index (`31.5 ms`) / Gemini API / Document Intelligence (`_upload_lock` + OCR)
    ↓
JSON Serialization → Nginx (gzip) → React Frontend
```

---

## 18. Data Transfer Analysis

- `GZipMiddleware(minimum_size=1000)` + Nginx `gzip on` active (`Content-Encoding: gzip` verified on `/` and `/api/ready`).
- `/api/auth/*` and `/api/admin/*` receive `Cache-Control: no-store`.
- Static assets receive `Cache-Control: public, max-age=15552000, immutable` (6 months).
- Uploaded documents are stored on disk under `APPLICANT_UPLOADS_DIR` and served via authorized download endpoints (not embedded in list JSON responses).

---

## 19. Observability Assessment

- **Present**:
  - `X-Correlation-ID` and `X-Response-Time-Ms` emitted by `request_diagnostics_middleware`.
  - Rolling latency/error snapshot (`_get_performance_metrics_snapshot()`), `/api/health`, `/api/ready`.
  - Hash-chained `audit_events`, `business_audit_events`, and `security_events`.
- **Missing / Gaps**:
  - `_route_latencies` uses raw `request.url.path` instead of parameterized route templates (`SEC-03`).
  - Correlation IDs are not automatically injected into all Python `logging` records via a `contextvars` filter.
  - No Prometheus/OpenTelemetry metrics export or external error-tracking integration.

---

## 20. Critical and High-Risk Findings

1. **`SEC-01` (Critical)**: Runtime `DATABASE_URL` connects as superuser `isense` (`rolbypassrls=True`), bypassing PostgreSQL RLS on all 50 tables.
   - *Fix*: Configure runtime connections to use `isense_app` (or execute `SET LOCAL ROLE isense_app` + `app.current_user_id`/`app.current_role` inside `get_db()`), reserving `isense` solely for Alembic migrations.
2. **`DOS-01` (High)**: `/api/ready` spawns `tesseract --version` and verifies the full audit chain synchronously on every request (`100.19%` CPU at 25 concurrency).
   - *Fix*: Cache Tesseract/audit checks on a TTL (e.g., 30–60s) or separate lightweight `/api/ready` from deep `/api/admin/health`.
3. **`DOS-02` (High)**: Global `_upload_lock` serializes OCR/document intelligence across all users.
   - *Fix*: Scope locking only to the brief in-memory metadata update, or offload OCR to a bounded background worker queue after fast upload persistence.
4. **`DOS-03` (High)**: Single Uvicorn worker, in-memory rate limiters, no Nginx `limit_req_zone`/`limit_conn_zone`, and no dedicated `/api/chat` or `/api/documents/upload` rate limits.
   - *Fix*: Add Nginx `limit_req_zone`, per-user AI/OCR rate limits, container resource limits in `docker-compose.yml`, and move rate-limit/session state to PostgreSQL/Redis before multi-worker scaling.
5. **`PERF-01` (High)**: `await file.read()` buffers full uploads in RAM before checking `15 MB` size limit.
   - *Fix*: Stream upload chunks with early size-limit abort before buffering/writing.
6. **`SEC-02` (High)**: Nginx static-asset `add_header` drops server-level security headers.
   - *Fix*: Repeat server security headers inside the static-asset `location` block or move `Cache-Control` / security headers to a shared include.
7. **`SEC-03` (High)**: Unbounded `_route_latencies` dict keyed by raw `request.url.path`.
   - *Fix*: Key metrics by `request.scope["route"].path` (or `"UNMATCHED"` for 404s) with a bounded LRU/max-key cap.

---

## 21. Medium and Low-Risk Findings

- **`SEC-04` (Medium)**: Global `client_max_body_size 55M` in `nginx.conf` applies to JSON endpoints; restrict `55M` to `/api/documents/upload` and cap general API bodies (e.g., `2M`).
- **`SEC-05` (Low)**: Conflicting `X-Frame-Options` (`SAMEORIGIN` in Nginx vs `DENY` in FastAPI). Standardize on `DENY` across both.

---

## 22. Recommended Remediation Plan (Stage 2.17)

1. **Priority 1 (Critical)**: Enforce `isense_app` non-superuser execution with tenant RLS context (`app.current_user_id`, `app.current_role`) in `db/database.py` (`SEC-01`).
2. **Priority 2 (High — Availability & DoS)**: Remove `_upload_lock` from around `run_document_intelligence_pipeline` (`DOS-02`), cache/decouple expensive checks out of `/api/ready` (`DOS-01`), stream upload size checks (`PERF-01`), and add per-user rate limits on `/api/chat` and `/api/documents/upload` + Nginx `limit_req_zone` (`DOS-03`).
3. **Priority 3 (High — Headers & Memory Safety)**: Key `_route_latencies` by parameterized route template (`SEC-03`), restore Nginx security headers on static assets (`SEC-02`), and tighten `client_max_body_size` per location (`SEC-04`).
4. **Priority 4 (Observability)**: Add `contextvars`-based `correlation_id` logging formatter and container resource limits in `docker-compose.yml`.

---

## 23. Unresolved Risks and Limitations

- **NOT TESTED**: Level 5 load (`50` concurrent users) was skipped after backend CPU reached `100.19%` at Level 4 (`25` concurrent users).
- **NOT TESTED**: Live Gemini LLM TTFT/latency under load (to avoid paid API usage).
- **NOT TESTED**: Live multi-MB OCR upload stress test against `isense_rag_backend`.
- **Single-Worker Architecture**: Multi-worker Uvicorn (`--workers > 1`) cannot be enabled safely until `users_db`/`sessions_db`/`_SlidingWindowRateLimiter` are no longer process-local.

---

## 24. Final Acceptance Assessment

**Decision: CONDITIONALLY ACCEPTED FOR LOCAL DEVELOPMENT — REQUIRES STAGE 2.17 HARDENING BEFORE PRODUCTION.**

Core authentication, RBAC, upload validation, and database indexing are solid, but runtime PostgreSQL superuser execution (`SEC-01`), `/api/ready` CPU amplification (`DOS-01`), global upload/OCR serialization (`DOS-02`), and single-worker in-memory state (`DOS-03`) must be resolved in Stage 2.17 prior to production deployment.
