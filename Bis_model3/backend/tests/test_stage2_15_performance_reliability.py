import time
import uuid
import pytest
from fastapi.testclient import TestClient

import main as main_module
from security import create_access_token, hash_password


def test_request_correlation_and_timing_headers():
    with TestClient(main_module.app) as client:
        r = client.get("/api/health", headers={"X-Correlation-ID": "req-s215-test"})
        assert r.status_code == 200
        assert r.headers.get("X-Correlation-ID") == "req-s215-test"
        assert float(r.headers.get("X-Response-Time-Ms", "-1")) >= 0.0


def test_system_health_exposes_perf_metrics_and_masked_db_config():
    uid = f"usr-s215-{uuid.uuid4().hex[:8]}"
    main_module.users_db[uid] = {
        "id": uid,
        "fullName": "S215 Admin",
        "email": f"{uid}@example.test",
        "passwordHash": hash_password("StrongPass@2026!"),
        "userType": "Super Administrator",
        "role": "super_admin",
        "accountStatus": "active",
    }
    tok, sid = create_access_token(uid)
    main_module.sessions_db[sid] = uid
    try:
        with TestClient(main_module.app) as client:
            client.get("/api/health")
            r = client.get("/api/admin/system/health", headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code == 200
            body = r.json()
            assert "performanceMetrics" in body
            assert "GET /api/health" in body["performanceMetrics"]["routes"]
            assert "dbConfig" in body
            assert "isense_local_dev" not in str(body["dbConfig"])
            assert body["ragStatus"]["ready"] is True
    finally:
        main_module.users_db.pop(uid, None)
        main_module.sessions_db.pop(sid, None)


def test_bis_search_cache_speedup_and_rag_retrieval_quality():
    with TestClient(main_module.app) as client:
        main_module.app_cache.clear("bis_search")
        t0 = time.perf_counter()
        r1 = client.get("/api/bis/search?query=LED+bulb")
        cold_ms = (time.perf_counter() - t0) * 1000
        assert r1.status_code == 200

        t1 = time.perf_counter()
        r2 = client.get("/api/bis/search?query=LED+bulb")
        warm_ms = (time.perf_counter() - t1) * 1000
        assert r2.status_code == 200
        assert r1.json() == r2.json()
        assert warm_ms <= cold_ms + 5.0

    # Deterministic RAG retrieval quality check (Recall@5 & MRR)
    eval_cases = [
        ("What Indian Standard applies to LED bulbs?", "16102"),
        ("What standard covers protective helmets for motorcycle riders?", "4151"),
        ("What BIS standard applies to stainless steel water bottles?", "17803"),
    ]
    hits = 0
    rr_sum = 0.0
    for q, expected_num in eval_cases:
        chunks = main_module.rag_engine.retrieve(q, top_k=5)
        assert len(chunks) > 0
        rank = None
        for idx, ch in enumerate(chunks, start=1):
            blob = f"{getattr(ch, 'standard_code', '')} {getattr(ch, 'title', '')} {getattr(ch, 'text', '')} {str(ch)}"
            if expected_num in blob:
                rank = idx
                break
        if rank is not None:
            hits += 1
            rr_sum += 1.0 / rank
    recall_at_5 = hits / len(eval_cases)
    mrr = rr_sum / len(eval_cases)
    assert recall_at_5 >= 0.66
    assert mrr >= 0.5
