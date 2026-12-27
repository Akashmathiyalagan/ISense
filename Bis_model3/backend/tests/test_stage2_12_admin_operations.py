import uuid
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

import main
from admin_operations import deliver_security_alert_notification


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user(role: str = "Manufacturer", country: str = "India"):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    role_key = role.lower().replace(" ", "_")
    if role_key == "security_administrator":
        role_key = "security_admin"
    elif role_key == "super_administrator":
        role_key = "super_admin"
    main.users_db[uid] = {
        "id": uid,
        "fullName": f"Stage212 {role}",
        "email": email,
        "passwordHash": main.hash_password("TestPass!234"),
        "phone": "+919876543210",
        "userType": role,
        "role": role_key,
        "organisation": "Stage212 Org",
        "countryOfManufacture": country,
        "applicantCountry": country,
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    tok, jti = main.create_access_token(uid)
    main.sessions_db[jti] = uid
    return uid, email, jti, {"Authorization": f"Bearer {tok}"}


def test_rbac_boundaries_self_escalation_and_last_super_admin(client):
    mfg_id, _, jti_m, hdrs_m = _create_user("Manufacturer")
    rev_id, _, jti_r, hdrs_r = _create_user("Reviewer")
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    sec_id, _, jti_s, hdrs_s = _create_user("Security Administrator")
    sup_id, _, jti_sup, hdrs_sup = _create_user("Super Administrator")
    try:
        # 1. Manufacturer blocked from all admin operations
        for method, path in [
            ("GET", "/api/admin/dashboard"),
            ("GET", "/api/admin/users"),
            ("GET", "/api/admin/reviewers"),
            ("GET", "/api/admin/roles"),
            ("GET", "/api/admin/regulatory/sources"),
            ("GET", "/api/admin/security/alerts"),
            ("GET", "/api/admin/system/health"),
        ]:
            assert client.request(method, path, headers=hdrs_m).status_code == 403

        # 2. Reviewer blocked from unrestricted user management, roles, regulatory, alerts, health
        assert client.get("/api/admin/users", headers=hdrs_r).status_code == 403
        assert client.get("/api/admin/regulatory/sources", headers=hdrs_r).status_code == 403
        assert client.get("/api/admin/security/alerts", headers=hdrs_r).status_code == 403
        assert client.get("/api/admin/system/health", headers=hdrs_r).status_code == 403

        # 3. Admin cannot self-escalate or grant admin/super_admin roles
        assert client.post(
            "/api/admin/roles/assign",
            params={"user_id": adm_id},
            json={"role": "super_admin", "reason": "Self escalation", "confirmed": True},
            headers=hdrs_a,
        ).status_code == 400
        assert client.post(
            "/api/admin/roles/assign",
            params={"user_id": mfg_id},
            json={"role": "security_admin", "reason": "Unauthorized grant", "confirmed": True},
            headers=hdrs_a,
        ).status_code == 403

        # 4. Security Admin can view security alerts & health, blocked from regulatory & assignments
        assert client.get("/api/admin/security/alerts", headers=hdrs_s).status_code == 200
        assert client.get("/api/admin/system/health", headers=hdrs_s).status_code == 200
        assert client.get("/api/admin/regulatory/sources", headers=hdrs_s).status_code == 403

        # 5. Last active Super Administrator cannot be demoted
        active_supers = [u["id"] for u in main.users_db.values() if u.get("role") == "super_admin"]
        if len(active_supers) == 1:
            assert client.post(
                "/api/admin/roles/assign",
                params={"user_id": sup_id},
                json={"role": "admin", "reason": "Attempt demote last super", "confirmed": True},
                headers=hdrs_s,
            ).status_code == 409

        # 6. Security Admin promotes Manufacturer -> Reviewer (revokes mfg sessions & audits)
        prom = client.post(
            "/api/admin/roles/assign",
            params={"user_id": mfg_id},
            json={"role": "reviewer", "reason": "Qualified BIS reviewer", "confirmed": True},
            headers=hdrs_s,
        )
        assert prom.status_code == 200
        assert prom.json()["canonicalRole"] == "reviewer"
        assert client.get("/api/settings", headers=hdrs_m).status_code == 401
    finally:
        for jti in (jti_m, jti_r, jti_a, jti_s, jti_sup):
            main.sessions_db.pop(jti, None)
        for uid in (mfg_id, rev_id, adm_id, sec_id, sup_id):
            main.users_db.pop(uid, None)


def test_user_suspension_reactivation_and_reviewer_assignment_isolation(client):
    mfg_id, _, jti_m, hdrs_m = _create_user("Manufacturer", country="Germany")
    rev1_id, _, jti_r1, hdrs_r1 = _create_user("Reviewer")
    rev2_id, _, jti_r2, hdrs_r2 = _create_user("Reviewer")
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    app_id = None
    try:
        # Dashboard counts foreign manufacturer
        dash = client.get("/api/admin/dashboard", headers=hdrs_a)
        assert dash.status_code == 200
        assert dash.json()["metrics"]["foreignManufacturers"] >= 1

        # Create application as manufacturer
        app_res = client.post(
            "/api/applications",
            json={
                "productName": "Stage212 Inverter", "productCategory": "Solar & Renewable Equipment",
                "manufacturer": "Stage212 Org", "countryOfOrigin": "Germany", "description": "Foreign app",
            },
            headers=hdrs_m,
        )
        app_id = app_res.json()["id"]

        # Assign to rev1, then reassign to rev2 -> rev1 loses audit access
        a1 = client.post(
            "/api/admin/assignments",
            json={"reviewerId": rev1_id, "applicationId": app_id, "note": "Initial review"},
            headers=hdrs_a,
        )
        assert a1.status_code == 200
        # Duplicate assignment rejected -> 409
        assert client.post(
            "/api/admin/assignments",
            json={"reviewerId": rev1_id, "applicationId": app_id},
            headers=hdrs_a,
        ).status_code == 409

        # Reassign to rev2
        a2 = client.patch(
            f"/api/admin/assignments/{a1.json()['id']}",
            json={"reviewerId": rev2_id, "note": "Workload rebalance"},
            headers=hdrs_a,
        )
        assert a2.status_code == 200
        assert client.get("/api/admin/audit/business", params={"application_id": app_id}, headers=hdrs_r1).json()["total"] == 0
        assert client.get("/api/admin/audit/business", params={"application_id": app_id}, headers=hdrs_r2).json()["total"] >= 1

        # Suspend & reactivate manufacturer
        susp = client.post(f"/api/admin/users/{mfg_id}/suspend", json={"reason": "Compliance hold"}, headers=hdrs_a)
        assert susp.status_code == 200
        assert client.get("/api/settings", headers=hdrs_m).status_code == 401
        reac = client.post(f"/api/admin/users/{mfg_id}/reactivate", json={"reason": "Cleared"}, headers=hdrs_a)
        assert reac.status_code == 200
        assert reac.json()["user"]["accountStatus"] == "active"
    finally:
        for jti in (jti_m, jti_r1, jti_r2, jti_a):
            main.sessions_db.pop(jti, None)
        for uid in (mfg_id, rev1_id, rev2_id, adm_id):
            main.users_db.pop(uid, None)


def test_regulatory_versioning_alerts_notifications_and_health_safety(client):
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    sec_id, _, jti_s, hdrs_s = _create_user("Security Administrator")
    sid = f"SRC-TEST-{uuid.uuid4().hex[:6].upper()}"
    try:
        # 1. Regulatory source create without official URL -> PENDING_VERIFICATION, then update preserves history
        c = client.post(
            "/api/admin/regulatory/sources",
            json={
                "sourceId": sid, "documentTitle": "Test QCO Draft",
                "standardOrQcoRef": "IS 99999", "effectiveDate": "2027-01-01", "reason": "Initial draft",
            },
            headers=hdrs_a,
        )
        assert c.status_code == 200
        assert c.json()["verification_status"] == "PENDING_VERIFICATION"

        u_url_only = client.patch(
            f"/api/admin/regulatory/sources/{sid}",
            json={"officialSourceUrl": "https://www.bis.gov.in/qco-test", "version": "1.5", "reason": "Official URL added, text not yet validated"},
            headers=hdrs_a,
        )
        assert u_url_only.status_code == 200
        assert u_url_only.json()["verification_status"] == "PENDING_VERIFICATION"

        u = client.patch(
            f"/api/admin/regulatory/sources/{sid}",
            json={
                "officialSourceUrl": "https://www.bis.gov.in/qco-test",
                "relevanceValidated": True,
                "regulatoryTextValidated": True,
                "version": "2.0",
                "reason": "Official Gazette relevance and text validated",
            },
            headers=hdrs_a,
        )
        assert u.status_code == 200
        assert u.json()["verification_status"] == "VERIFIED"
        assert len(u.json()["historicalVersions"]) == 2

        # 2. Security alert lifecycle + notification deduplication & bounded retries
        ev = main.central_audit_service.record_event(
            event_type="cross_tenant_attempt", event_category="SECURITY",
            actor_id="usr-attacker", actor_role="manufacturer", target_type="application",
            target_id="APP-X", action="access", outcome="DENIED", severity="HIGH",
        )
        alerts = client.get("/api/admin/security/alerts", headers=hdrs_s).json()["alerts"]
        target_alert = next(a for a in alerts if a["actorId"] == "usr-attacker")

        ack = client.post(f"/api/admin/security/alerts/{target_alert['id']}/acknowledge", json={"note": "Reviewing"}, headers=hdrs_s)
        assert ack.json()["status"] == "ACKNOWLEDGED"
        assert client.post(f"/api/admin/security/alerts/{target_alert['id']}/resolve", json={"note": "ok"}, headers=hdrs_s).status_code == 422
        res = client.post(f"/api/admin/security/alerts/{target_alert['id']}/resolve", json={"note": "False alarm verified"}, headers=hdrs_s)
        assert res.json()["status"] == "RESOLVED"
        assert len(res.json()["history"]) >= 2

        # Notification deduplication & bounded retries
        sent_calls = []
        d1 = deliver_security_alert_notification(
            alert=target_alert, recipient_email="secops@example.com",
            audit_service=main.central_audit_service,
            send_email_fn=lambda r, s, b, h=None: sent_calls.append(r),
        )
        assert d1["status"] == "ACCEPTED"
        d2 = deliver_security_alert_notification(
            alert=target_alert, recipient_email="secops@example.com",
            audit_service=main.central_audit_service,
            send_email_fn=lambda r, s, b, h=None: sent_calls.append(r),
        )
        assert d2["status"] == "DEDUPLICATED"
        assert len(sent_calls) == 1

        # 3. Health endpoints must not leak secrets or internal paths
        h = client.get("/api/admin/system/health", headers=hdrs_s)
        assert h.status_code == 200
        h_text = h.text.lower()
        assert "smtp_password" not in h_text
        assert "jwt_secret" not in h_text
        assert "/app/storage" not in h_text
    finally:
        reg = getattr(main.rag_engine, "source_registry", None)
        if reg and sid in (reg.data.get("sources") or {}):
            reg.data["sources"].pop(sid, None)
            reg._save()
        main.sessions_db.pop(jti_a, None)
        main.sessions_db.pop(jti_s, None)
        main.users_db.pop(adm_id, None)
        main.users_db.pop(sec_id, None)


def test_scheme_coverage_and_official_classification_boundaries(client):
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    try:
        res = client.get("/api/admin/regulatory/schemes", headers=hdrs_a)
        assert res.status_code == 200
        schemes = {s["id"]: s for s in res.json()["schemes"]}
        for required_id in ("scheme_i_isi", "fmcs_foreign_isi", "scheme_ii_crs", "scheme_iv_coc", "scheme_x_omnibus"):
            assert required_id in schemes
            sc = schemes[required_id]
            assert sc["officialSchemeName"]
            assert sc["verificationStatus"] in {"VERIFIED", "PENDING_VERIFICATION"}
            assert "domesticApplicable" in sc and "foreignApplicable" in sc
            assert "requiredDocuments" in sc
        # Scheme I and FMCS are separate (product scheme vs foreign-manufacturer pathway)
        assert schemes["scheme_i_isi"]["schemeType"] == "PRODUCT_CERTIFICATION_SCHEME"
        assert schemes["scheme_i_isi"]["foreignApplicable"] == "PATHWAY_DEPENDENT"
        assert schemes["fmcs_foreign_isi"]["schemeType"] == "FOREIGN_MANUFACTURER_PATHWAY"
        assert schemes["fmcs_foreign_isi"]["domesticApplicable"] is False
        assert schemes["scheme_iv_coc"]["verificationStatus"] == "PENDING_VERIFICATION"
        assert schemes["scheme_x_omnibus"]["verificationStatus"] == "PENDING_VERIFICATION"
        assert any("bis.gov.in" in u for u in schemes["fmcs_foreign_isi"]["regulatorySourceRefs"])
    finally:
        main.sessions_db.pop(jti_a, None)
        main.users_db.pop(adm_id, None)


def test_historical_application_snapshot_preservation_and_reevaluation(client):
    mfg_id, _, jti_m, hdrs_m = _create_user("Manufacturer")
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    created_app_id = None
    orig_scheme = next(dict(s) for s in main.regulatory_schemes_db if s["id"] == "scheme_ii_crs")
    try:
        # 1. Create application under current scheme_ii_crs version
        c_res = client.post(
            "/api/applications",
            json={
                "productName": "Wireless Keyboard",
                "productCategory": "Electronics & IT Equipment",
                "manufacturer": "Snapshot Mfg",
                "countryOfOrigin": "India",
                "description": "Bluetooth keyboard",
                "certificationScheme": "Scheme II / CRS",
            },
            headers=hdrs_m,
        )
        assert c_res.status_code == 200
        app_data = c_res.json()
        created_app_id = app_data["id"]
        initial_snap = app_data["regulatorySnapshot"]
        assert initial_snap["schemeId"] == "scheme_ii_crs"
        assert initial_snap["schemeVersion"] == orig_scheme["version"]

        # 2. Admin updates scheme_ii_crs -> version increments
        upd = client.patch(
            "/api/admin/regulatory/schemes/scheme_ii_crs",
            json={"airConditional": "Updated AIR policy", "reason": "Stage 2.12.1 test update"},
            headers=hdrs_a,
        )
        assert upd.status_code == 200
        new_ver = upd.json()["version"]
        assert new_ver == orig_scheme["version"] + 1

        # 3. Historical application retains original snapshot (no silent recalculation)
        fetched = client.get(f"/api/applications/{created_app_id}", headers=hdrs_m).json()
        assert fetched["regulatorySnapshot"]["snapshotId"] == initial_snap["snapshotId"]
        assert fetched["regulatorySnapshot"]["schemeVersion"] == orig_scheme["version"]
        assert len(fetched["evaluationHistory"]) == 1

        # 4. Authorised re-evaluation creates a new snapshot, retains old + new, and audits
        re_ev = client.post(
            f"/api/applications/{created_app_id}/re-evaluate",
            json={"reason": "Re-evaluate against updated CRS scheme"},
            headers=hdrs_a,
        )
        assert re_ev.status_code == 200
        re_data = re_ev.json()
        assert re_data["regulatorySnapshot"]["schemeVersion"] == new_ver
        assert re_data["regulatorySnapshot"]["previousSnapshotId"] == initial_snap["snapshotId"]
        assert len(re_data["evaluationHistory"]) == 2
        assert re_data["evaluationHistory"][0]["snapshotId"] == initial_snap["snapshotId"]
    finally:
        for s in main.regulatory_schemes_db:
            if s["id"] == "scheme_ii_crs":
                s.clear()
                s.update(orig_scheme)
        if created_app_id:
            main.applications_db[:] = [a for a in main.applications_db if a.get("id") != created_app_id]
            main.requirements_db.pop(created_app_id, None)
        main.sessions_db.pop(jti_m, None)
        main.sessions_db.pop(jti_a, None)
        main.users_db.pop(mfg_id, None)
        main.users_db.pop(adm_id, None)


def test_security_admin_boundaries_and_direct_api_escalation(client):
    mfg_id, _, jti_m, hdrs_m = _create_user("Manufacturer")
    sec_id, _, jti_s, hdrs_s = _create_user("Security Administrator")
    try:
        # Security Admin cannot modify regulatory sources, schemes, or ordinary manufacturer accounts
        assert client.post(
            "/api/admin/regulatory/sources",
            json={"documentTitle": "Blocked", "reason": "Unauthorized"},
            headers=hdrs_s,
        ).status_code == 403
        assert client.patch(
            "/api/admin/regulatory/schemes/scheme_i_isi",
            json={"active": False, "reason": "Unauthorized"},
            headers=hdrs_s,
        ).status_code == 403
        assert client.post(
            f"/api/admin/users/{mfg_id}/suspend",
            json={"reason": "Unauthorized"},
            headers=hdrs_s,
        ).status_code == 403
        # Manufacturer direct API escalation blocked
        assert client.post(
            "/api/admin/roles/assign",
            params={"user_id": mfg_id},
            json={"role": "admin", "reason": "Direct API bypass", "confirmed": True},
            headers=hdrs_m,
        ).status_code == 403
    finally:
        main.sessions_db.pop(jti_m, None)
        main.sessions_db.pop(jti_s, None)
        main.users_db.pop(mfg_id, None)
        main.users_db.pop(sec_id, None)


def test_critical_admin_action_failure_injection_and_rollback(client):
    mfg_id, _, jti_m, _ = _create_user("Manufacturer")
    rev_id, _, jti_r, _ = _create_user("Reviewer")
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    app_id = f"APP-{uuid.uuid4().hex[:8].upper()}"
    main.applications_db.insert(0, {"id": app_id, "userId": mfg_id, "productName": "Test Router", "status": "Documents Pending"})
    try:
        # Inject audit_store failure on critical actions -> fail-closed 500 + rollback
        with patch.object(main.audit_store, "record_event", side_effect=RuntimeError("simulated sqlite disk full")):
            r_susp = client.post(f"/api/admin/users/{mfg_id}/suspend", json={"reason": "Failure test"}, headers=hdrs_a)
            assert r_susp.status_code == 503
            assert r_susp.json()["detail"]["code"] == "CRITICAL_OPERATION_PERSISTENCE_FAILED"
            assert "simulated sqlite" not in r_susp.text
            assert main.users_db[mfg_id]["accountStatus"] == "active"
            assert jti_m in main.sessions_db

            r_asg = client.post("/api/admin/assignments", json={"reviewerId": rev_id, "applicationId": app_id}, headers=hdrs_a)
            assert r_asg.status_code == 503
            assert r_asg.json()["detail"]["code"] == "CRITICAL_OPERATION_PERSISTENCE_FAILED"
            assert not any(a["applicationId"] == app_id for a in main.reviewer_assignments_db)

            r_sch = client.patch("/api/admin/regulatory/schemes/scheme_i_isi", json={"active": False, "reason": "Fail test"}, headers=hdrs_a)
            assert r_sch.status_code == 503
            assert r_sch.json()["detail"]["code"] == "CRITICAL_OPERATION_PERSISTENCE_FAILED"
            assert next(s for s in main.regulatory_schemes_db if s["id"] == "scheme_i_isi")["active"] is True
    finally:
        main.applications_db[:] = [a for a in main.applications_db if a.get("id") != app_id]
        main.sessions_db.pop(jti_m, None)
        main.sessions_db.pop(jti_r, None)
        main.sessions_db.pop(jti_a, None)
        main.users_db.pop(mfg_id, None)
        main.users_db.pop(rev_id, None)
        main.users_db.pop(adm_id, None)


def test_all_15_critical_actions_failure_injection(client):
    mfg_id, _, jti_m, _ = _create_user("Manufacturer")
    rev1_id, _, jti_r1, _ = _create_user("Reviewer")
    rev2_id, _, jti_r2, _ = _create_user("Reviewer")
    adm_id, _, jti_a, hdrs_a = _create_user("Admin")
    sec_id, _, jti_s, hdrs_s = _create_user("Security Administrator")
    sup_id, _, jti_sup, hdrs_sup = _create_user("Super Administrator")
    app_id = f"APP-{uuid.uuid4().hex[:8].upper()}"
    sid = f"SRC-FAIL-{uuid.uuid4().hex[:6].upper()}"
    main.applications_db.insert(0, {
        "id": app_id, "userId": mfg_id, "productName": "Failure Test UPS",
        "productCategory": "Electronics & IT Equipment", "certificationScheme": "Scheme II / CRS",
        "status": "Documents Pending",
    })
    main.central_audit_service.record_event(
        event_type="cross_tenant_attempt", event_category="SECURITY",
        actor_id="usr-fail-alert", actor_role="manufacturer", target_type="auth",
        target_id="login", action="login", outcome="DENIED", severity="HIGH",
    )
    alert = next(a for a in main.central_audit_service.list_alerts(limit=20) if a["actorId"] == "usr-fail-alert")
    # Create an active assignment and source beforehand for reassignment/removal/update tests
    asg = client.post("/api/admin/assignments", json={"reviewerId": rev1_id, "applicationId": app_id}, headers=hdrs_a).json()
    client.post("/api/admin/regulatory/sources", json={"sourceId": sid, "documentTitle": "Fail Test Doc", "reason": "Setup"}, headers=hdrs_a)
    def _assert_503_contract(resp):
        assert resp.status_code == 503
        body = resp.json()
        assert body["detail"]["code"] == "CRITICAL_OPERATION_PERSISTENCE_FAILED"
        assert "temporarily unavailable" in body["detail"]["message"].lower()
        low = resp.text.lower()
        for forbidden in ("simulated", "sqlite", "runtimeerror", "traceback", "/app/storage"):
            assert forbidden not in low

    try:
        with patch.object(main.audit_store, "record_event", side_effect=RuntimeError("simulated sqlite disk full")):
            # 1. User suspension
            r = client.post(f"/api/admin/users/{mfg_id}/suspend", json={"reason": "Fail"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert main.users_db[mfg_id]["accountStatus"] == "active" and jti_m in main.sessions_db
            # 2. User reactivation (mark suspended temporarily first)
            main.users_db[mfg_id]["accountStatus"] = "suspended"
            r = client.post(f"/api/admin/users/{mfg_id}/reactivate", json={"reason": "Fail"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert main.users_db[mfg_id]["accountStatus"] == "suspended"
            main.users_db[mfg_id]["accountStatus"] = "active"
            # 3. Session revocation
            r = client.post(f"/api/admin/users/{mfg_id}/revoke-sessions", headers=hdrs_a)
            _assert_503_contract(r)
            assert jti_m in main.sessions_db
            # 4. Role assignment & role change
            r = client.post("/api/admin/roles/assign", params={"user_id": mfg_id}, json={"role": "reviewer", "reason": "Fail role", "confirmed": True}, headers=hdrs_sup)
            _assert_503_contract(r)
            assert main.users_db[mfg_id]["role"] == "manufacturer" and jti_m in main.sessions_db
            r = client.post(f"/api/admin/users/{mfg_id}/role", json={"role": "Reviewer"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert main.users_db[mfg_id]["role"] == "manufacturer"
            # 5. Reviewer assignment
            r = client.post("/api/admin/assignments", json={"reviewerId": rev2_id, "applicationId": app_id}, headers=hdrs_a)
            _assert_503_contract(r)
            # 6. Reviewer reassignment
            r = client.patch(f"/api/admin/assignments/{asg['id']}", json={"reviewerId": rev2_id}, headers=hdrs_a)
            _assert_503_contract(r)
            assert next(a for a in main.reviewer_assignments_db if a["id"] == asg["id"])["status"] == "active"
            # 7. Reviewer unassignment
            r = client.delete(f"/api/admin/assignments/{asg['id']}", headers=hdrs_a)
            _assert_503_contract(r)
            assert next(a for a in main.reviewer_assignments_db if a["id"] == asg["id"])["status"] == "active"
            # 8. Regulatory source create & update
            r = client.post("/api/admin/regulatory/sources", json={"sourceId": sid + "-NEW", "documentTitle": "Should Rollback", "reason": "Fail"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert (sid + "-NEW") not in main.rag_engine.source_registry.data["sources"]
            r = client.patch(f"/api/admin/regulatory/sources/{sid}", json={"documentTitle": "Mutated", "reason": "Fail"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert main.rag_engine.source_registry.data["sources"][sid]["document_title"] == "Fail Test Doc"
            # 9. Regulatory scheme update
            r = client.patch("/api/admin/regulatory/schemes/scheme_i_isi", json={"active": False, "reason": "Fail"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert next(s for s in main.regulatory_schemes_db if s["id"] == "scheme_i_isi")["active"] is True
            # 10-14. Security incident acknowledge, assign, resolve, reopen, note
            v0 = alert["version"]
            for endpoint, body in [
                (f"/api/admin/security/alerts/{alert['id']}/acknowledge", {"note": "Fail"}),
                (f"/api/admin/security/alerts/{alert['id']}/assign", {"assignedTo": sec_id, "note": "Fail"}),
                (f"/api/admin/security/alerts/{alert['id']}/resolve", {"note": "Fail explanation"}),
                (f"/api/admin/security/alerts/{alert['id']}/reopen", {"note": "Fail"}),
                (f"/api/admin/security/alerts/{alert['id']}/note", {"note": "Fail note"}),
            ]:
                r = client.post(endpoint, json=body, headers=hdrs_s)
                _assert_503_contract(r)
                assert main.central_audit_service.get_alert_by_id(alert["id"])["version"] == v0
            # 15. Application re-evaluation
            r = client.post(f"/api/applications/{app_id}/re-evaluate", json={"reason": "Fail re-eval"}, headers=hdrs_a)
            _assert_503_contract(r)
            assert next(a for a in main.applications_db if a["id"] == app_id).get("regulatorySnapshot") is None

        # Also verify state persistence failure (save_state_strict) returns identical 503 contract + rollback
        with patch.object(main, "save_state_strict", side_effect=OSError("simulated disk write failure")):
            r_state = client.post("/api/admin/roles/assign", params={"user_id": mfg_id}, json={"role": "reviewer", "reason": "State fail test", "confirmed": True}, headers=hdrs_sup)
            _assert_503_contract(r_state)
            assert main.users_db[mfg_id]["role"] == "manufacturer" and jti_m in main.sessions_db
            r_re = client.post(f"/api/applications/{app_id}/re-evaluate", json={"reason": "State fail re-eval"}, headers=hdrs_a)
            _assert_503_contract(r_re)
            assert next(a for a in main.applications_db if a["id"] == app_id).get("regulatorySnapshot") is None
    finally:
        reg = getattr(main.rag_engine, "source_registry", None)
        if reg and sid in (reg.data.get("sources") or {}):
            reg.data["sources"].pop(sid, None)
            reg._save()
        main.reviewer_assignments_db[:] = [a for a in main.reviewer_assignments_db if a.get("applicationId") != app_id]
        main.applications_db[:] = [a for a in main.applications_db if a.get("id") != app_id]
        for jti in (jti_m, jti_r1, jti_r2, jti_a, jti_s, jti_sup):
            main.sessions_db.pop(jti, None)
        for uid in (mfg_id, rev1_id, rev2_id, adm_id, sec_id, sup_id):
            main.users_db.pop(uid, None)


def test_notification_retry_exhaustion_permanent_fail_and_concurrency(client):
    import concurrent.futures
    from admin_operations import deliver_security_alert_notification

    ev = main.central_audit_service.record_event(
        event_type="cross_tenant_attempt", event_category="SECURITY",
        actor_id="usr-notif-test", actor_role="manufacturer", target_type="auth",
        target_id="login", action="login", outcome="DENIED", severity="HIGH",
    )
    alerts = main.central_audit_service.list_alerts(limit=20)
    alert = next(a for a in alerts if a["actorId"] == "usr-notif-test")

    # 1. Permanent SMTP authentication error fails immediately (1 attempt -> FAILED)
    class SMTPAuthenticationError(Exception):
        pass

    perm_calls = []
    def _perm_fail(r, s, b, h=None):
        perm_calls.append(r)
        raise SMTPAuthenticationError("535 Authentication credentials invalid")

    res_perm = deliver_security_alert_notification(
        alert=alert, recipient_email="permfail@example.com",
        audit_service=main.central_audit_service, send_email_fn=_perm_fail, max_retries=2,
    )
    assert res_perm["status"] == "FAILED"
    assert res_perm["attempts"] == 1
    assert "535" not in (res_perm.get("lastError") or "")

    # 2. Transient SMTP timeout exhausts retries (3 attempts -> EXHAUSTED)
    trans_calls = []
    def _trans_fail(r, s, b, h=None):
        trans_calls.append(r)
        raise TimeoutError("SMTP timed out")

    res_exh = deliver_security_alert_notification(
        alert=alert, recipient_email="exhaust@example.com",
        audit_service=main.central_audit_service, send_email_fn=_trans_fail, max_retries=2,
    )
    assert res_exh["status"] == "EXHAUSTED"
    assert res_exh["attempts"] == 3
    assert len(trans_calls) == 3

    # 3. Concurrent delivery requests for same recipient -> only 1 ACCEPTED, rest DEDUPLICATED
    conc_calls = []
    def _send_one(_idx):
        return deliver_security_alert_notification(
            alert=alert, recipient_email="concurrent@example.com",
            audit_service=main.central_audit_service,
            send_email_fn=lambda r, s, b, h=None: conc_calls.append(r),
            max_retries=1,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_send_one, range(5)))
    statuses = [r["status"] for r in results]
    assert statuses.count("ACCEPTED") == 1
    assert statuses.count("DEDUPLICATED") == 4
    assert len(conc_calls) == 1


def test_notification_restart_recovery():
    from admin_operations import recover_pending_notifications

    main.central_audit_service.record_event(
        event_type="cross_tenant_attempt", event_category="SECURITY",
        actor_id="usr-recover-test", actor_role="manufacturer", target_type="auth",
        target_id="session", action="validate", outcome="DENIED", severity="HIGH",
    )
    alert = next(a for a in main.central_audit_service.list_alerts(limit=20) if a["actorId"] == "usr-recover-test")
    claimed = main.central_audit_service.claim_notification_delivery(
        alert_id=alert["id"], recipient="recover@example.com", channel="email"
    )
    assert claimed is not None
    assert claimed["status"] == "PENDING"

    sent = []
    recovered = recover_pending_notifications(
        audit_service=main.central_audit_service,
        send_email_fn=lambda r, s, b, h=None: sent.append(r),
        max_retries=2,
    )
    match = next(r for r in recovered if r["id"] == claimed["id"])
    assert match["status"] == "ACCEPTED"
    assert match["deliveredAt"] is not None
    assert "recover@example.com" in sent


def test_incident_lifecycle_notes_and_concurrent_optimistic_lock(client):
    sec_id, _, jti_s, hdrs_s = _create_user("Security Administrator")
    try:
        main.central_audit_service.record_event(
            event_type="cross_tenant_attempt", event_category="SECURITY",
            actor_id="usr-inc-lock", actor_role="manufacturer", target_type="auth",
            target_id="token", action="verify", outcome="DENIED", severity="HIGH",
        )
        alert = next(a for a in client.get("/api/admin/security/alerts", headers=hdrs_s).json()["alerts"] if a["actorId"] == "usr-inc-lock")
        v1 = alert["version"]

        # Note & Reopen
        noted = client.post(
            f"/api/admin/security/alerts/{alert['id']}/note",
            json={"note": "Initial triage note", "expectedVersion": v1},
            headers=hdrs_s,
        )
        assert noted.status_code == 200
        v2 = noted.json()["version"]
        assert v2 == v1 + 1

        # Stale expectedVersion returns 409 Conflict
        stale = client.post(
            f"/api/admin/security/alerts/{alert['id']}/acknowledge",
            json={"note": "Stale ack", "expectedVersion": v1},
            headers=hdrs_s,
        )
        assert stale.status_code == 409

        # Valid acknowledge -> resolve -> reopen
        ack = client.post(f"/api/admin/security/alerts/{alert['id']}/acknowledge", json={"note": "Ack", "expectedVersion": v2}, headers=hdrs_s)
        assert ack.status_code == 200
        res = client.post(f"/api/admin/security/alerts/{alert['id']}/resolve", json={"note": "Mitigated IP block", "expectedVersion": ack.json()["version"]}, headers=hdrs_s)
        assert res.status_code == 200
        assert res.json()["status"] == "RESOLVED"
        reop = client.post(f"/api/admin/security/alerts/{alert['id']}/reopen", json={"note": "Follow-up needed", "expectedVersion": res.json()["version"]}, headers=hdrs_s)
        assert reop.status_code == 200
        assert reop.json()["status"] == "OPEN"
        assert len(reop.json()["history"]) >= 4
    finally:
        main.sessions_db.pop(jti_s, None)
        main.users_db.pop(sec_id, None)


def test_health_readiness_degraded_and_unhealthy_states(client):
    sec_id, _, jti_s, hdrs_s = _create_user("Security Administrator")
    try:
        assert client.get("/api/health").json()["status"] == "alive"
        r_ok = client.get("/api/ready")
        assert r_ok.status_code == 200
        assert r_ok.json()["readiness"] in {"ready", "degraded"}

        # Simulate audit DB integrity failure -> 503 unhealthy
        with patch.object(main.central_audit_service, "verify_integrity", return_value={"valid": False}):
            r_bad = client.get("/api/ready")
            assert r_bad.status_code == 503
            assert r_bad.json()["readiness"] == "unhealthy"
            h_bad = client.get("/api/admin/system/health", headers=hdrs_s)
            assert h_bad.status_code == 200
            assert h_bad.json()["readiness"] == "unhealthy"
            assert h_bad.json()["components"]["auditDb"] == "unavailable"
    finally:
        main.sessions_db.pop(jti_s, None)
        main.users_db.pop(sec_id, None)
