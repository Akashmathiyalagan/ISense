import os
import time
import uuid
import pytest
from fastapi.testclient import TestClient

import main
from audit_store import AuditTrailStore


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
    return uid, email, {"Authorization": f"Bearer {token}"}


def test_audit_store_hash_chain_redaction_idempotency_and_retention(tmp_path):
    store = AuditTrailStore(db_path=str(tmp_path / "audit.sqlite3"))
    e1 = store.record_event(
        actor_id="u-1",
        actor_label="u1@example.com",
        actor_role="manufacturer",
        category="auth",
        action="login_success",
        target_type="session",
        target_id="sid-1",
        result="SUCCESS",
        ip_address="203.0.113.45",
        details={"password": "SecretPassword!", "otp": "123456", "apiKey": "AIzaSyFakeKey1234567890ABCD", "note": "ok"},
        idempotency_key="idem-1",
    )
    # Duplicate idempotency key returns existing event without duplicating
    e1_dup = store.record_event(
        actor_id="u-1",
        actor_label="u1@example.com",
        actor_role="manufacturer",
        category="auth",
        action="login_success",
        target_type="session",
        target_id="sid-1",
        idempotency_key="idem-1",
    )
    assert e1["id"] == e1_dup["id"]
    assert e1["ipAddress"] == "203.0.113.0/24"
    assert e1["details"]["password"] == "[REDACTED]"
    assert e1["details"]["otp"] == "[REDACTED]"
    assert e1["details"]["apiKey"] == "[REDACTED]"

    # Pseudonymisation preserves hash chain
    store.pseudonymise_actor("u-1")
    assert store.verify_chain()["valid"] is True
    q = store.query_events(page=1, page_size=10)
    assert q["total"] == 1
    assert q["logs"][0]["actorEmail"].startswith("Deleted User (")

    # Retention purge works only when invoked
    with store._connect() as conn:
        conn.execute("UPDATE audit_events SET created_epoch = ?", (time.time() - 400 * 86400,))
    assert store.purge_expired(retention_days=365) == 1
    assert store.query_events()["total"] == 0


def test_audit_api_rbac_lifecycle_pagination_and_csv(client):
    mfg_id, mfg_email, mfg_hdrs = _create_user_and_token("Manufacturer")
    rev_id, rev_email, rev_hdrs = _create_user_and_token("Reviewer")
    adm_id, adm_email, adm_hdrs = _create_user_and_token("Admin")
    created_app_id = None
    try:
        # Unauthorised audit access -> 401/403
        assert client.get("/api/admin/audit-logs").status_code == 401
        assert client.get("/api/admin/audit-logs", headers=mfg_hdrs).status_code == 403
        assert client.get("/api/admin/audit-logs", headers=rev_hdrs).status_code == 403
        assert client.get("/api/admin/audit-logs/export", headers=mfg_hdrs).status_code == 403
        assert client.post("/api/admin/audit-logs/retention", json={"retentionDays": 365}, headers=mfg_hdrs).status_code == 403

        # Modification/deletion of audit records prevented (405 Method Not Allowed)
        assert client.delete("/api/admin/audit-logs", headers=adm_hdrs).status_code == 405
        assert client.patch("/api/admin/audit-logs", json={}, headers=adm_hdrs).status_code == 405

        # Manufacturer creates & edits application
        c_res = client.post(
            "/api/applications",
            headers=mfg_hdrs,
            json={
                "productName": "Audit QA Lamp",
                "productCategory": "Lighting",
                "manufacturer": "QA Org",
                "countryOfOrigin": "India",
                "description": "Initial audit test",
            },
        )
        assert c_res.status_code == 200
        created_app_id = c_res.json()["id"]

        e_res = client.patch(
            f"/api/applications/{created_app_id}",
            headers=mfg_hdrs,
            json={"version": 1, "description": "Updated audit test"},
        )
        assert e_res.status_code == 200

        # Pagination & filtering
        page1 = client.get("/api/admin/audit-logs", params={"page": 1, "page_size": 5, "category": "application"}, headers=adm_hdrs)
        assert page1.status_code == 200
        body = page1.json()
        assert len(body["logs"]) <= 5
        assert "summary" in body
        actions = {row["action"] for row in body["logs"]}
        assert "application_created" in actions
        assert "application_edited" in actions

        # CSV export
        csv_res = client.get("/api/admin/audit-logs/export", headers=adm_hdrs)
        assert csv_res.status_code == 200
        assert "text/csv" in csv_res.headers.get("content-type", "")
        assert "Event ID,Timestamp (UTC)" in csv_res.text

        # Account deletion pseudonymises actor
        del_res = client.request(
            "DELETE",
            "/api/auth/account",
            headers=mfg_hdrs,
            json={"password": "TestPass!234", "confirmation": "DELETE"},
        )
        assert del_res.status_code == 200
        after_del = client.get("/api/admin/audit-logs", params={"actor": mfg_id}, headers=adm_hdrs).json()
        assert any(r["actorEmail"].startswith("Deleted User (") for r in after_del["logs"])
    finally:
        if created_app_id:
            main.applications_db[:] = [a for a in main.applications_db if a.get("id") != created_app_id]
            main.requirements_db.pop(created_app_id, None)
            main.application_revisions_db.pop(created_app_id, None)
        main.users_db.pop(mfg_id, None)
        main.users_db.pop(rev_id, None)
        main.users_db.pop(adm_id, None)
