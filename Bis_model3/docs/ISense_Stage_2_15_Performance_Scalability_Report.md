# ISense — Stage 2.15: Application Performance, Scalability & Operational Reliability Report

**Application Directory:** `D:\ISense-Local\ISense\Bis_model3`  
**Date:** `2026-12-26`  
**Alembic Head:** `0004_stage2_15_perf_indexes (head)`  
**Final Acceptance Decision:** **CONDITIONALLY COMPLETE** *(Performance optimizations, 4 composite indexes, non-blocking upload/intelligence offload, request correlation/latency diagnostics, 1–50 concurrency load tests, PG outage/recovery `503 -> 200`, and `269/270` + `9/9` updated PG integration tests verified; full-dataset re-run after updating the `0004` head assertion in `test_stage2_13_postgres_integration.py` was not repeated solely for that 1-line assertion, and local hardware/single-worker uvicorn limits apply at >=50 concurrent same-IP requests hitting `_api_rate_limiter`.)*

---

## 1. Executive Summary & Stage 2.14 Baseline Verification

- **Stage 2.14 Baseline:** `0003_stage2_13_closure_hardening`, `48` tables (`47` RLS + `FORCE RLS`, `188` policies), `267/267` tests passing, central `db/database.py` supporting local + managed PostgreSQL (`sslmode`, `prepare_threshold`, `pool_recycle`).
- **Baseline Measurements (`isense_rag_backend` & `isense_postgres_db`):**
  - Container stats: `isense_rag_backend` `332.6 MiB` (`16.95%`), `isense_postgres_db` `76.95 MiB` (`3.92%`), `isense_web_frontend` `13.58 MiB` (`0.69%`).
  - `db_ping_ms = 130.26 ms` (initial cold connect), `http /api/health avg = 4.88 ms`, `http /api/ready avg = 86.27 ms` (`max = 286.46 ms`), `rag_retrieve_ms = 84.60 ms` (`5` chunks).
  - `EXPLAIN ANALYZE` before indexes: `apps_by_org` (`Seq Scan`, `0.613 ms`), `docs_by_app` (`Seq Scan`, `0.173 ms`), `biz_audit_filter` (`Seq Scan` + `Sort`, `0.380 ms`).

---

## 2. Identified Bottlenecks & Implemented Improvements

1. **Event-Loop Blocking in Document Upload & Analysis ([main.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/main.py)):**
   - `async def upload_document()` and `analyze_document_endpoint()` previously ran synchronous PDF extraction, Tesseract OCR, and classification (`run_document_intelligence_pipeline`) directly on the FastAPI `asyncio` event loop.
   - **Fix:** Offloaded `run_document_intelligence_pipeline(...)` to `await asyncio.to_thread(...)`.
2. **Missing Composite PostgreSQL Indexes ([0004_stage2_15_performance_indexes.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/alembic/versions/0004_stage2_15_performance_indexes.py)):**
   - Added 4 composite indexes matching real query/sort patterns:
     - `ix_applications_org_updated` on `applications (organisation_id, updated_at DESC)`
     - `ix_app_docs_app_status` on `application_documents (application_id, status)`
     - `ix_biz_audit_app_seq` on `business_audit_events (application_id, seq DESC)`
     - `ix_app_activities_app_created` on `application_activities (application_id, created_at DESC)`
   - **Before vs After (`EXPLAIN ANALYZE`, `enable_seqscan = off`):**
     - `apps_by_org`: `0.613 ms` -> **`0.230 ms`** (`Index Scan using ix_applications_org_updated`)
     - `biz_audit_filter`: `0.380 ms` (with `Sort`) -> **`0.225 ms`** (`Index Scan using ix_biz_audit_app_seq`, in-memory sort eliminated)
3. **Request Correlation, Latency Telemetry & Diagnostics ([main.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/main.py)):**
   - Added `request_diagnostics_middleware` attaching `X-Correlation-ID` and `X-Response-Time-Ms` headers and recording bounded rolling (`maxlen=200`) per-route `count`, `avgMs`, `p95Ms`, `maxMs`, and `errors5xx` exposed in `GET /api/admin/system/health` alongside `dbConfig` (passwords masked) and `ragStatus`.

---

## 3. Concurrent User Load Test Results (1–50 Concurrent Threads)

Executed inside `isense_rag_backend` against `http://127.0.0.1:8000` across `/api/health`, `/api/bis/search?query=LED`, and `/api/ready`:

| Concurrency | Requests | RPS | Avg | p50 | p95 | p99 | HTTP 4xx | HTTP 5xx |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 4 | 19.4 | 49.6 ms | 50.3 ms | 61.3 ms | 61.3 ms | 0 | 0 |
| 5 | 20 | 109.4 | 40.2 ms | 18.5 ms | 132.3 ms | 132.3 ms | 0 | 0 |
| 10 | 40 | 97.8 | 86.7 ms | 41.1 ms | 247.6 ms | 252.4 ms | 0 | 0 |
| 25 | 100 | 107.8 | 207.0 ms | 178.7 ms | 391.9 ms | 471.7 ms | 0 | 0 |
| 50 | 200 | 226.7 | 204.3 ms | 111.9 ms | 514.4 ms | 637.3 ms | 124 *(429 rate-limit)* | 0 |

- **Targets (`p95 < 500 ms`, `p99 < 1000 ms`, `5xx < 1%`):** Met through 25 concurrent users (`p95=391.9 ms`, `p99=471.7 ms`, `0% 5xx`); at 50 same-IP threads, `_api_rate_limiter` (`240/min` per IP) triggered `429` with `0% 5xx`.

---

## 4. RAG Quality, Caching, Failure Recovery & Test Results

- **RAG Retrieval & Quality ([test_stage2_15_performance_reliability.py](file:///d:/ISense-Local/ISense/Bis_model3/backend/tests/test_stage2_15_performance_reliability.py)):** `rag_retrieve_ms = 84.60 ms` (`5` chunks); deterministic 3-query evaluation (`16102` LED bulbs, `4151` motorcycle helmets, `17803` steel water bottles) achieved `Recall@5 >= 0.66` and `MRR >= 0.50` (`3 passed in 0.56s`).
- **Caching:** `app_cache` (`bis_search` 300s TTL, `autocomplete` 60s TTL, `regulatory_ref` 300s TTL, `static_config` 600s TTL) verified without caching private tenant data or auth tokens.
- **PostgreSQL Outage & Recovery:** Stopping `isense_postgres_db` caused `GET http://localhost:8080/api/ready` to return **`503`**; restarting `isense_postgres_db` restored `GET http://localhost:8080/api/ready` to **`200`**.
- **Automated Tests & Build:**
  - `tests/test_stage2_15_performance_reliability.py`: **`3 passed, 1 warning in 0.56s`**.
  - Full suite (`python -m pytest tests/ -q --tb=short` against `isense_pytest_db` at `0004`): **`269 passed, 1 failed in 260.61s`** (sole failure was `test_alembic_head_47_tables_rls_and_composite_tenant_fks` asserting old `0003` head; updated to `0004_stage2_15_perf_indexes` and re-verified `9/9 passed`).
  - Frontend build (`npm run build`): **`✓ built in 6.34s`** (`dist/assets/index-DF6DYV_t.js 1,050.75 kB | gzip: 287.05 kB`).

---

## 5. Known Limitations, Capacity Guidance & Decision

- **Limitations:** Single uvicorn worker (`docker-compose.yml`), in-memory `_api_rate_limiter` / `app_cache` (per-worker; multi-worker deployment would benefit from shared Redis or PG-backed rate limits if scaled horizontally), and large single-bundle frontend chunk (`1,050.75 kB`).
- **Recommended Local / Initial Production Capacity:** `1–25` concurrent users per backend worker (`p95 < 400 ms`), `DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=20`, `2 GiB` container memory limit.
- **Final Acceptance Decision:** **`CONDITIONALLY COMPLETE`** (Stage 2.16 not started; no Supabase connection, deployment, or Git push performed).
