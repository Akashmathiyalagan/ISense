import time
import uuid
import pytest
from fastapi.testclient import TestClient

import main
from cache import TTLCache, app_cache
from rag_engine import rag_engine


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user_and_token(role: str = "Manufacturer"):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    user = {
        "id": uid,
        "fullName": f"Test {role}",
        "email": email,
        "passwordHash": main.hash_password("TestPass!234"),
        "phone": "+919876543210",
        "userType": role,
        "role": role.lower(),
        "organisation": "QA Org",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    main.users_db[uid] = user
    token, jti = main.create_access_token(uid)
    main.sessions_db[jti] = uid
    return uid, {"Authorization": f"Bearer {token}"}


def test_ttl_cache_eviction_and_config_stats():
    c = TTLCache(max_entries=10)
    for i in range(12):
        c.set("bis_search", f"q-{i}", {"idx": i}, ttl_seconds=60.0 + i)
    stats = c.stats()
    assert stats["entries"] == 10
    assert stats["evictions"] >= 2
    assert "ttlConfigSeconds" in stats
    assert stats["status"] == "active"
    time.sleep(0.01)


def test_privacy_consent_and_public_config(client):
    app_cache.clear()
    # Unauthenticated consent post rejected
    valid_consent_body = {
        "consentVersion": "1.0",
        "policyVersion": "2026-12-01",
        "decision": "accepted_all",
        "categories": {"strictlyNecessary": True, "analytics": True, "functional": True, "marketing": True},
        "source": "banner",
    }
    assert client.post("/api/privacy/consent", json=valid_consent_body).status_code == 401

    # Public config cached
    r1 = client.get("/api/config/public")
    r2 = client.get("/api/config/public")
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["policyVersion"] == "2026-12-01"
    assert app_cache.stats()["hits"] >= 1

    uid, headers = _create_user_and_token("Manufacturer")
    try:
        res = client.post(
            "/api/privacy/consent",
            headers=headers,
            json={
                "consentVersion": "1.0",
                "policyVersion": "2026-12-01",
                "decision": "customised",
                "categories": {
                    "strictlyNecessary": True,
                    "analytics": False,
                    "functional": True,
                    "marketing": False,
                },
                "source": "settings",
            },
        )
        assert res.status_code == 200
        assert res.json()["status"] == "recorded"

        # Invalid decision rejected
        bad = client.post(
            "/api/privacy/consent",
            headers=headers,
            json={
                "consentVersion": "1.0",
                "policyVersion": "2026-12-01",
                "decision": "invalid_decision",
                "categories": {"strictlyNecessary": True},
                "source": "banner",
            },
        )
        assert bad.status_code == 422
    finally:
        main.users_db.pop(uid, None)


def test_cache_isolation_and_invalidation(client):
    app_cache.clear()
    u1, h1 = _create_user_and_token("Manufacturer")
    u2, h2 = _create_user_and_token("Manufacturer")
    adm, hadm = _create_user_and_token("Admin")
    try:
        # Autocomplete cache is isolated per user
        assert client.get("/api/products/autocomplete", params={"q": "led"}, headers=h1).status_code == 200
        assert client.get("/api/products/autocomplete", params={"q": "led"}, headers=h2).status_code == 200
        assert f"{u1}:led" in [k for ns, k in app_cache._store.keys() if ns == "autocomplete"]
        assert f"{u2}:led" in [k for ns, k in app_cache._store.keys() if ns == "autocomplete"]

        # Creating an application invalidates only that user's autocomplete cache
        c_res = client.post(
            "/api/applications",
            headers=h1,
            json={
                "productName": "Stage2.6 Test Lamp",
                "productCategory": "Lighting & Electrotechnical",
                "manufacturer": "QA Org",
                "countryOfOrigin": "India",
                "description": "Test lamp for cache invalidation",
            },
        )
        assert c_res.status_code == 200
        app_id = c_res.json()["id"]
        assert f"{u1}:led" not in [k for ns, k in app_cache._store.keys() if ns == "autocomplete"]
        assert f"{u2}:led" in [k for ns, k in app_cache._store.keys() if ns == "autocomplete"]

        # Regulatory reload invalidates bis_search cache
        assert client.get("/api/bis/search", params={"query": "helmet"}).status_code == 200
        assert "helmet" in [k for ns, k in app_cache._store.keys() if ns == "bis_search"]
        rag_engine.reload_knowledge_base()
        assert "helmet" not in [k for ns, k in app_cache._store.keys() if ns == "bis_search"]

        # Admin namespace clear & validation
        assert client.post("/api/admin/cache/clear", params={"namespace": "bad_ns"}, headers=hadm).status_code == 400
        assert client.post("/api/admin/cache/clear", params={"namespace": "autocomplete"}, headers=h1).status_code == 403
        assert client.post("/api/admin/cache/clear", params={"namespace": "autocomplete"}, headers=hadm).status_code == 200

        # Clean up created app
        main.applications_db[:] = [a for a in main.applications_db if a.get("id") != app_id]
        main.requirements_db.pop(app_id, None)
    finally:
        main.users_db.pop(u1, None)
        main.users_db.pop(u2, None)
        main.users_db.pop(adm, None)
