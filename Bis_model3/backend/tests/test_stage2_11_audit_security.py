import io
import sqlite3
import threading
import uuid
import pytest
from fastapi.testclient import TestClient

import main
from audit_service import CentralAuditService


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user(role: str = "Manufacturer"):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    main.users_db[uid] = {
        "id": uid,
        "fullName": f"Audit {role}",
        "email": email,
        "passwordHash": main.hash_password("TestPass!234"),
        "phone": "+919876543210",
        "userType": role,
        "role": role.lower(),
        "organisation": "Audit Test Org",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    tok, jti = main.create_access_token(uid)
    main.sessions_db[jti] = uid
    return uid, jti, {"Authorization": f"Bearer {tok}"}


def test_redaction_hash_chain_concurrency_and_tamper_detection(tmp_path):
    svc = CentralAuditService(db_path=str(tmp_path / "audit_test.sqlite3"))

    # 1. Sensitive information redaction
    ev = svc.record_event(
        event_type="document_uploaded",
        event_category="BUSINESS",
        actor_id="usr-1",
        actor_role="manufacturer",
        target_type="document",
        target_id="doc-1",
        action="upload",
        before_state={"password": "SuperSecretPassword123!", "otp": "482913"},
        after_state={"api_key": "AIzaSyDummySecretKey123456789012345", "extractedText": "Confidential full PDF text"},
        metadata={
            "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig",
            "smtpPassword": "smtp-secret-value",
            "safeField": "IS 13252",
        },
    )
    assert ev["eventId"].startswith("evt-")
    assert ev["prevHash"] == "0" * 64
    assert ev["retentionCategory"] == "BUSINESS_REGULATORY"

    # Verify persisted SQLite row never contains secrets
    with sqlite3.connect(svc.db_path) as conn:
        row_dump = str(conn.execute("SELECT before_state_json, after_state_json, metadata_json FROM business_audit_events").fetchone())
    for secret in ("SuperSecretPassword123!", "482913", "AIzaSyDummy", "eyJhbGciOiJIUzI1NiJ9", "smtp-secret-value", "Confidential full PDF text"):
        assert secret not in row_dump
    assert "IS 13252" in row_dump

    # 2. Concurrent writes preserve hash chain
    errors = []
    def _worker(idx: int):
        try:
            for j in range(5):
                svc.record_event(
                    event_type="application_edited",
                    event_category="BUSINESS",
                    actor_id=f"usr-{idx}",
                    actor_role="manufacturer",
                    target_type="application",
                    target_id=f"APP-{idx}-{j}",
                    action="edit",
                )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert svc.verify_integrity()["valid"] is True

    # 3. Alert threshold & deduplication (5 failed logins -> 1 alert)
    for _ in range(7):
        svc.record_event(
            event_type="login_failed",
            event_category="SECURITY",
            actor_id="usr-brute",
            actor_role="anonymous",
            target_type="session",
            target_id="login",
            action="login",
            outcome="FAILURE",
            severity="MEDIUM",
        )
    alerts = svc.list_alerts()
    brute_alerts = [a for a in alerts if a["alertType"] == "login_failed" and a["actorId"] == "usr-brute"]
    assert len(brute_alerts) == 1

    # 4. Tamper detection records CRITICAL audit_integrity_failure security event
    with sqlite3.connect(svc.db_path) as conn:
        conn.execute("UPDATE business_audit_events SET change_summary = 'TAMPERED' WHERE seq = 1")
        conn.commit()
    broken = svc.verify_integrity()
    assert broken["valid"] is False
    assert broken["chains"]["BUSINESS"]["valid"] is False
    sec = svc.query_events(event_category="SECURITY", event_type="audit_integrity_failure")
    assert sec["total"] >= 1


def test_audit_rbac_tenant_isolation_correlation_and_export(client):
    mfg_a, jti_a, hdrs_a = _create_user("Manufacturer")
    mfg_b, jti_b, hdrs_b = _create_user("Manufacturer")
    rev_id, jti_r, hdrs_r = _create_user("Reviewer")
    adm_id, jti_adm, hdrs_adm = _create_user("Admin")
    try:
        # Manufacturer cannot access admin audit endpoints -> 403
        assert client.get("/api/admin/audit/business", headers=hdrs_a).status_code == 403
        assert client.get("/api/admin/audit/security", headers=hdrs_a).status_code == 403
        assert client.get("/api/admin/audit/integrity", headers=hdrs_a).status_code == 403
        assert client.get("/api/admin/audit/alerts", headers=hdrs_a).status_code == 403
        assert client.post("/api/admin/audit/export", json={"eventCategory": "BUSINESS"}, headers=hdrs_a).status_code == 403

        # Reviewer can access business audit, NOT security audit
        assert client.get("/api/admin/audit/business", headers=hdrs_r).status_code == 200
        assert client.get("/api/admin/audit/security", headers=hdrs_r).status_code == 403

        # Manufacturer A creates app & uploads PDF -> correlated events
        app_res = client.post(
            "/api/applications",
            json={
                "productName": "Audit Test Lamp",
                "productCategory": "Lighting",
                "manufacturer": "Audit Test Org",
                "countryOfOrigin": "India",
                "description": "Stage 2.11 correlation test",
            },
            headers=hdrs_a,
        )
        assert app_res.status_code == 200
        app_id = app_res.json()["id"]

        pdf = (
            b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >> endobj\n"
            b"trailer << /Root 1 0 R >>\n%%EOF\n"
        )
        up = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("audit_spec.pdf", io.BytesIO(pdf), "application/pdf")},
            headers=hdrs_a,
        )
        assert up.status_code == 200
        doc_id = up.json()["id"]

        # Manufacturer A sees own business activity; Manufacturer B does not
        my_a = client.get("/api/audit/my-activity", params={"document_id": doc_id}, headers=hdrs_a).json()
        assert my_a["total"] >= 2
        corr_ids = {e["correlationId"] for e in my_a["events"]}
        assert len(corr_ids) == 1  # Upload, classify, validate share same correlationId
        my_b = client.get("/api/audit/my-activity", params={"document_id": doc_id}, headers=hdrs_b).json()
        assert my_b["total"] == 0

        # Manufacturer B cannot read Manufacturer A's event detail
        ev_id = my_a["events"][0]["eventId"]
        assert client.get(f"/api/admin/audit/events/{ev_id}", headers=hdrs_b).status_code == 403
        assert client.get(f"/api/admin/audit/events/{ev_id}", headers=hdrs_a).status_code == 200

        # Admin can query business, security, integrity, and export CSV
        biz_adm = client.get("/api/admin/audit/business", params={"page": 1, "page_size": 10}, headers=hdrs_adm)
        assert biz_adm.status_code == 200
        assert "retentionPolicy" in biz_adm.json()

        exp = client.post("/api/admin/audit/export", json={"eventCategory": "BUSINESS"}, headers=hdrs_adm)
        assert exp.status_code == 200
        assert "Event ID" in exp.text
    finally:
        for jti in (jti_a, jti_b, jti_r, jti_adm):
            main.sessions_db.pop(jti, None)
        for uid in (mfg_a, mfg_b, rev_id, adm_id):
            main.users_db.pop(uid, None)


def test_stage2_11_1_reviewer_isolation_fail_closed_legal_hold_and_csv_injection(client, tmp_path):
    from unittest.mock import patch
    # 1. Empty DB & restart-append + deleted-row detection
    svc = CentralAuditService(db_path=str(tmp_path / "chain_restart.sqlite3"))
    assert svc.verify_integrity()["valid"] is True
    e1 = svc.record_event(
        event_type="application_created", event_category="BUSINESS",
        actor_id="u1", actor_role="manufacturer", target_type="application", target_id="APP-1", action="create",
        change_summary="=CMD|'/C calc'!A0",
    )
    e2 = svc.record_event(
        event_type="document_uploaded", event_category="BUSINESS",
        actor_id="u1", actor_role="manufacturer", target_type="document", target_id="doc-1", application_id="APP-1", action="upload",
        change_summary=" +1+1",
    )
    # Simulate process restart with new CentralAuditService instance on same DB
    svc2 = CentralAuditService(db_path=str(tmp_path / "chain_restart.sqlite3"))
    e3 = svc2.record_event(
        event_type="document_verified", event_category="BUSINESS",
        actor_id="rev-1", actor_role="reviewer", target_type="document", target_id="doc-1", application_id="APP-1", action="verify",
    )
    assert svc2.verify_integrity()["valid"] is True

    # CSV formula injection protection
    csv_out = svc2.export_csv(event_category="BUSINESS")
    assert "'=CMD" in csv_out
    assert "' +1+1" in csv_out

    # Legal hold preserves aged record & floor rejects < 365 days
    with pytest.raises(ValueError):
        svc2.enforce_retention(event_category="BUSINESS", retention_days=30, dry_run=True)
    hold = svc2.place_legal_hold("application", "APP-1", "Pending dispute", "adm-1")
    with sqlite3.connect(svc2.db_path) as conn:
        conn.execute("UPDATE business_audit_events SET created_epoch = ? WHERE event_id IN (?, ?)", (1000.0, e1["eventId"], e2["eventId"]))
        conn.commit()
    ret = svc2.enforce_retention(event_category="BUSINESS", retention_days=400, dry_run=False)
    assert ret["preservedByLegalHold"] == 2
    assert ret["deletedCount"] == 0
    assert svc2.release_legal_hold(hold["id"]) is True

    # Deleted middle row detection + non-recursive alert check
    with sqlite3.connect(svc2.db_path) as conn:
        conn.execute("DELETE FROM business_audit_events WHERE event_id = ?", (e2["eventId"],))
        conn.commit()
    assert svc2.verify_integrity()["valid"] is False
    assert svc2.verify_integrity()["valid"] is False  # second call must not loop/crash

    # 2. Reviewer assignedApplications isolation + fail-closed audit on critical password change + real workflow events
    mfg_id, jti_m, hdrs_m = _create_user("Manufacturer")
    rev_id, jti_r, hdrs_r = _create_user("Reviewer")
    adm_id, jti_a, hdrs_a = _create_user("Admin")
    try:
        app_res = client.post(
            "/api/applications",
            json={
                "productName": "Hardening Lamp", "productCategory": "Lighting",
                "manufacturer": "Audit Test Org", "countryOfOrigin": "India", "description": "Hardening test",
            },
            headers=hdrs_m,
        )
        app_id = app_res.json()["id"]
        # Reviewer assigned only to APP-OTHER cannot see app_id events
        main.users_db[rev_id]["assignedApplications"] = ["APP-OTHER"]
        rev_list = client.get("/api/admin/audit/business", params={"application_id": app_id}, headers=hdrs_r)
        assert rev_list.status_code == 200
        assert rev_list.json()["total"] == 0

        # Reviewer assigned to app_id CAN see app_id events
        main.users_db[rev_id]["assignedApplications"] = [app_id]
        rev_list2 = client.get("/api/admin/audit/business", params={"application_id": app_id}, headers=hdrs_r)
        assert rev_list2.json()["total"] >= 1
        ev_id = rev_list2.json()["events"][0]["eventId"]
        assert client.get(f"/api/admin/audit/events/{ev_id}", headers=hdrs_r).status_code == 200

        # Fail-closed: if audit service fails during password_changed, returns 503
        with patch.object(main.central_audit_service, "record_event", side_effect=RuntimeError("disk full")):
            cp_fail = client.post(
                "/api/settings/change-password",
                json={"currentPassword": "TestPass!234", "newPassword": "NewPass!2345"},
                headers=hdrs_m,
            )
        assert cp_fail.status_code == 503

        # Admin legal hold & retention floor API
        assert client.post(
            "/api/admin/audit/retention/enforce",
            json={"eventCategory": "BUSINESS", "retentionDays": 10, "dryRun": True},
            headers=hdrs_a,
        ).status_code == 400
        lh = client.post(
            "/api/admin/audit/legal-holds",
            json={"targetType": "application", "targetId": app_id, "reason": "QA Hold"},
            headers=hdrs_a,
        )
        assert lh.status_code == 200
        assert client.delete(f"/api/admin/audit/legal-holds/{lh.json()['id']}", headers=hdrs_a).status_code == 200
    finally:
        for jti in (jti_m, jti_r, jti_a):
            main.sessions_db.pop(jti, None)
        for uid in (mfg_id, rev_id, adm_id):
            main.users_db.pop(uid, None)
