import time
import uuid
import pytest
from fastapi.testclient import TestClient
import main
from cache import TTLCache, app_cache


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
        "phone": "",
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
    return uid, email, {"Authorization": f"Bearer {token}"}


def test_ttl_cache_expiration_and_isolation():
    c = TTLCache(max_entries=20)
    c.set("ns", "u1:query", {"v": 1}, ttl_seconds=0.1)
    assert c.get("ns", "u1:query") == {"v": 1}
    assert c.get("ns", "u2:query") is None
    time.sleep(0.15)
    assert c.get("ns", "u1:query") is None
    stats = c.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 2


def test_admin_rbac_suspension_roles_audit_and_cache(client):
    app_cache.clear()
    # Unauthenticated -> 401
    assert client.get("/api/admin/overview").status_code == 401
    assert client.get("/api/admin/audit-logs").status_code == 401
    assert client.post("/api/admin/cache/clear").status_code == 401

    mfg_id, mfg_email, mfg_headers = _create_user_and_token("Manufacturer")
    rev_id, rev_email, rev_headers = _create_user_and_token("Reviewer")
    admin_id, admin_email, admin_headers = _create_user_and_token("Admin")
    try:
        # Manufacturer -> 403 on all admin-only APIs
        assert client.get("/api/admin/overview", headers=mfg_headers).status_code == 403
        assert client.post("/api/admin/cache/clear", headers=mfg_headers).status_code == 403
        assert client.post(f"/api/admin/users/{rev_id}/suspend", json={"reason": "x"}, headers=mfg_headers).status_code == 403
        assert client.post(f"/api/admin/users/{rev_id}/role", json={"role": "Reviewer"}, headers=mfg_headers).status_code == 403
        assert client.get("/api/admin/audit-logs", headers=mfg_headers).status_code == 403

        # Reviewer -> 403 on admin-only APIs
        assert client.get("/api/admin/overview", headers=rev_headers).status_code == 403
        assert client.post("/api/admin/cache/clear", headers=rev_headers).status_code == 403
        assert client.post(f"/api/admin/users/{mfg_id}/suspend", json={"reason": "x"}, headers=rev_headers).status_code == 403
        assert client.get("/api/admin/audit-logs", headers=rev_headers).status_code == 403

        # Role escalation attempts rejected
        assert client.post(f"/api/admin/users/{mfg_id}/role", json={"role": "Admin"}, headers=admin_headers).status_code == 400
        assert client.post(f"/api/admin/users/{admin_id}/role", json={"role": "Manufacturer"}, headers=admin_headers).status_code == 400
        assert client.post(f"/api/admin/users/{admin_id}/suspend", json={"reason": "self"}, headers=admin_headers).status_code == 400

        # Admin assigns & revokes Reviewer role
        r_role = client.post(f"/api/admin/users/{mfg_id}/role", json={"role": "Reviewer"}, headers=admin_headers)
        assert r_role.status_code == 200
        assert r_role.json()["user"]["userType"] == "Reviewer"

        # Admin suspends user -> existing JWT invalidated & login blocked
        r_susp = client.post(f"/api/admin/users/{mfg_id}/suspend", json={"reason": "Policy test"}, headers=admin_headers)
        assert r_susp.status_code == 200
        assert r_susp.json()["revokedSessions"] >= 1
        assert client.get("/api/auth/me", headers=mfg_headers).status_code == 401
        assert client.get("/api/applications", headers=mfg_headers).status_code == 401
        assert client.post("/api/auth/login", json={"email": mfg_email, "password": "TestPass!234"}).status_code == 403

        # Admin reactivates user -> login succeeds again
        r_react = client.post(f"/api/admin/users/{mfg_id}/reactivate", headers=admin_headers)
        assert r_react.status_code == 200
        assert client.post("/api/auth/login", json={"email": mfg_email, "password": "TestPass!234"}).status_code == 200

        # Cache hit/miss & clear via admin
        assert client.get("/api/bis/search", params={"query": "LED lamp"}).status_code == 200
        assert client.get("/api/bis/search", params={"query": "LED lamp"}).status_code == 200
        ov = client.get("/api/admin/overview", headers=admin_headers)
        assert ov.status_code == 200
        data = ov.json()
        assert data["cache"]["hits"] >= 1
        assert "approxBytes" in data["cache"]
        assert "systemHealth" in data

        clr = client.post("/api/admin/cache/clear", headers=admin_headers)
        assert clr.status_code == 200
        assert clr.json()["cleared"] >= 1

        # Audit logs recorded without secrets
        aud = client.get("/api/admin/audit-logs", headers=admin_headers)
        assert aud.status_code == 200
        actions = {item["action"] for item in aud.json()["logs"]}
        assert {"admin_access_denied", "role_changed", "user_suspended", "user_reactivated", "cache_cleared"}.issubset(actions)
    finally:
        main.users_db.pop(mfg_id, None)
        main.users_db.pop(rev_id, None)
        main.users_db.pop(admin_id, None)
