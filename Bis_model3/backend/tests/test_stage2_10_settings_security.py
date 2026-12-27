import time
import uuid
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user(role: str = "Manufacturer"):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    main.users_db[uid] = {
        "id": uid,
        "fullName": f"Stage210 {role}",
        "email": email,
        "passwordHash": main.hash_password("TestPass!234"),
        "phone": "+919876543210",
        "userType": role,
        "role": role.lower(),
        "organisation": "Original Mfg Co",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    tok, jti = main.create_access_token(uid)
    main.sessions_db[jti] = uid
    return uid, email, tok, jti, {"Authorization": f"Bearer {tok}"}


def test_session_revocation_jwt_invalidation_and_session_count(client):
    uid, _, tok1, jti1, hdrs1 = _create_user("Admin")
    tok2, jti2 = main.create_access_token(uid)
    main.sessions_db[jti2] = uid
    hdrs2 = {"Authorization": f"Bearer {tok2}"}
    try:
        s = client.get("/api/settings", headers=hdrs1)
        assert s.status_code == 200
        assert s.json()["security"]["activeSessionsCount"] == 2

        # Sign out other sessions revokes tok2 server-side
        res = client.post("/api/settings/logout-other-sessions", headers=hdrs1)
        assert res.status_code == 200
        assert res.json()["revokedCount"] == 1
        assert client.get("/api/settings", headers=hdrs2).status_code == 401
        assert client.get("/api/settings", headers=hdrs1).status_code == 200
        assert client.get("/api/settings", headers=hdrs1).json()["security"]["activeSessionsCount"] == 1
    finally:
        main.sessions_db.pop(jti1, None)
        main.sessions_db.pop(jti2, None)
        main.users_db.pop(uid, None)


def test_email_otp_abuse_cooldown_replacement_expiry_and_lockout(client):
    uid_a, email_a, _, jti_a, hdrs_a = _create_user("Manufacturer")
    uid_b, email_b, _, jti_b, _ = _create_user("Manufacturer")
    sent = []
    try:
        ver = client.get("/api/settings", headers=hdrs_a).json()["settingsVersion"]
        # Duplicate email rejected -> 409
        assert client.patch(
            "/api/settings/profile",
            json={"email": email_b, "expectedVersion": ver},
            headers=hdrs_a,
        ).status_code == 409

        new_e1 = f"e1_{uid_a}@example.com"
        with patch("main.send_email_otp", side_effect=lambda recipient, otp, **kw: sent.append((recipient, otp))):
            r1 = client.patch("/api/settings/profile", json={"email": new_e1, "expectedVersion": ver}, headers=hdrs_a)
            assert r1.status_code == 200
            ver = r1.json()["settingsVersion"]

            # Immediate resend for same email blocked by 60s cooldown -> 429
            r_cool = client.patch("/api/settings/profile", json={"email": new_e1, "expectedVersion": ver}, headers=hdrs_a)
            assert r_cool.status_code == 429

            # Replacing pending email with a new target issues fresh challenge & invalidates old OTP
            new_e2 = f"e2_{uid_a}@example.com"
            r2 = client.patch("/api/settings/profile", json={"email": new_e2, "expectedVersion": ver}, headers=hdrs_a)
            assert r2.status_code == 200

        old_otp = sent[0][1]
        new_otp = sent[1][1]
        if old_otp != new_otp:
            assert client.post("/api/settings/email/verify", json={"otp": old_otp}, headers=hdrs_a).status_code == 400

        # Remaining 4 wrong attempts (5 total with old_otp attempt) lock out challenge
        wrong_otp = "000000" if new_otp != "000000" else "111111"
        for _ in range(4):
            assert client.post("/api/settings/email/verify", json={"otp": wrong_otp}, headers=hdrs_a).status_code == 400
        assert client.post("/api/settings/email/verify", json={"otp": new_otp}, headers=hdrs_a).status_code == 429

        # Expired challenge rejected -> 400
        with patch("main.send_email_otp", side_effect=lambda recipient, otp, **kw: sent.append((recipient, otp))):
            ver = client.get("/api/settings", headers=hdrs_a).json()["settingsVersion"]
            client.patch("/api/settings/profile", json={"email": f"e3_{uid_a}@example.com", "expectedVersion": ver}, headers=hdrs_a)
        main.users_db[uid_a]["pendingEmailChallenge"]["expiresAt"] = time.time() - 10
        assert client.post("/api/settings/email/verify", json={"otp": sent[-1][1]}, headers=hdrs_a).status_code == 400
    finally:
        main.sessions_db.pop(jti_a, None)
        main.sessions_db.pop(jti_b, None)
        main.users_db.pop(uid_a, None)
        main.users_db.pop(uid_b, None)


def test_cookie_consent_persistence_withdrawal_and_strictly_necessary(client):
    uid, _, _, jti, hdrs = _create_user("Manufacturer")
    try:
        # Customised consent persisted
        r1 = client.post(
            "/api/privacy/consent",
            json={
                "consentVersion": "1.0",
                "policyVersion": "2026-12-01",
                "decision": "customised",
                "categories": {"strictlyNecessary": False, "analytics": True, "functional": True, "marketing": False},
                "source": "settings",
            },
            headers=hdrs,
        )
        assert r1.status_code == 200
        c1 = r1.json()["consent"]
        assert c1["categories"]["strictlyNecessary"] is True  # Cannot be disabled
        assert c1["categories"]["analytics"] is True
        assert c1["withdrawnAt"] is None

        # Reject optional records withdrawal timestamp
        r2 = client.post(
            "/api/privacy/consent",
            json={
                "consentVersion": "1.0",
                "policyVersion": "2026-12-01",
                "decision": "rejected_optional",
                "categories": {"strictlyNecessary": True, "analytics": False, "functional": False, "marketing": False},
                "source": "settings",
            },
            headers=hdrs,
        )
        assert r2.status_code == 200
        assert r2.json()["consent"]["withdrawnAt"] is not None
        g = client.get("/api/privacy/consent", headers=hdrs)
        assert g.status_code == 200
        assert g.json()["decision"] == "rejected_optional"
    finally:
        main.sessions_db.pop(jti, None)
        main.users_db.pop(uid, None)


def test_application_profile_isolation_partial_updates_and_support_security(client):
    uid_a, _, _, jti_a, hdrs_a = _create_user("Manufacturer")
    uid_b, _, _, jti_b, hdrs_b = _create_user("Manufacturer")
    app_id = None
    try:
        # Create an application under Original Mfg Co
        app_res = client.post(
            "/api/applications",
            json={
                "productName": "Stage 210 Lamp",
                "productCategory": "Lighting",
                "manufacturer": "Original Mfg Co",
                "countryOfOrigin": "India",
                "description": "Isolation test",
            },
            headers=hdrs_a,
        )
        assert app_res.status_code == 200
        app_id = app_res.json()["id"]

        # Update User A company -> existing application manufacturer stays "Original Mfg Co"
        ver = client.get("/api/settings", headers=hdrs_a).json()["settingsVersion"]
        upd = client.patch(
            "/api/settings/profile",
            json={"organisation": "Changed Mfg Co", "expectedVersion": ver},
            headers=hdrs_a,
        )
        assert upd.status_code == 200
        app_after = client.get(f"/api/applications/{app_id}", headers=hdrs_a).json()
        assert app_after["manufacturer"] == "Original Mfg Co"

        # Partial preference update preserves unrelated settings
        ver = upd.json()["settingsVersion"]
        p1 = client.patch(
            "/api/settings/preferences",
            json={"preferences": {"appearance": "dark"}, "expectedVersion": ver},
            headers=hdrs_a,
        )
        assert p1.status_code == 200
        p2 = client.patch(
            "/api/settings/preferences",
            json={"notifications": {"whatsappNotifications": True}, "expectedVersion": p1.json()["settingsVersion"]},
            headers=hdrs_a,
        )
        assert p2.status_code == 200
        assert p2.json()["preferences"]["appearance"] == "dark"
        assert p2.json()["notifications"]["whatsappNotifications"] is True

        # Support ticket sanitization, ownership isolation, and rate limiting
        for i in range(5):
            t_res = client.post(
                "/api/support/ticket",
                json={"subject": f"Issue <script>alert({i})</script>", "description": "Valid detailed description for testing."},
                headers=hdrs_a,
            )
            assert t_res.status_code == 200
        # 6th request in window -> 429
        assert client.post(
            "/api/support/ticket",
            json={"subject": "Spam ticket", "description": "Valid detailed description for testing."},
            headers=hdrs_a,
        ).status_code == 429

        tickets_a = client.get("/api/support/tickets", headers=hdrs_a).json()
        assert len(tickets_a) == 5
        assert "<script>" not in tickets_a[0]["subject"]
        # User B sees 0 of User A's tickets
        assert client.get("/api/support/tickets", headers=hdrs_b).json() == []
    finally:
        main.sessions_db.pop(jti_a, None)
        main.sessions_db.pop(jti_b, None)
        main.users_db.pop(uid_a, None)
        main.users_db.pop(uid_b, None)
