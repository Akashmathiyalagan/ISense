import uuid
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user_and_token(role: str = "Manufacturer"):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    main.users_db[uid] = {
        "id": uid,
        "fullName": "QA User",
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
    token, jti = main.create_access_token(uid)
    main.sessions_db[jti] = uid
    return uid, email, {"Authorization": f"Bearer {token}"}


def test_settings_auth_and_no_secret_leakage(client):
    assert client.get("/api/settings").status_code == 401
    assert client.patch("/api/settings/profile", json={"fullName": "X"}).status_code == 401
    assert client.patch("/api/settings/preferences", json={"preferences": {"language": "Hindi (hi-IN)"}}).status_code == 401
    assert client.post("/api/settings/change-password", json={"currentPassword": "a", "newPassword": "NewPass!234"}).status_code == 401
    assert client.post("/api/settings/logout-other-sessions").status_code == 401
    assert client.post("/api/support/ticket", json={"subject": "Help", "description": "Need assistance here"}).status_code == 401


def test_profile_update_email_reverification_and_company_review_flag(client):
    uid, orig_email, hdrs = _create_user_and_token("Manufacturer")
    captured_otps = []
    try:
        s0 = client.get("/api/settings", headers=hdrs)
        assert s0.status_code == 200
        ver = s0.json()["settingsVersion"]

        # Update company & factory -> sets requiresApplicationReview=True, role unchanged
        p1 = client.patch(
            "/api/settings/profile",
            json={
                "fullName": "QA Updated",
                "organisation": "New Factory Co",
                "applicantCountry": "Germany",
                "countryOfManufacture": "Germany",
                "factoryLocation": "Munich, Germany",
                "role": "admin",  # ignored/not writable
                "expectedVersion": ver,
            },
            headers=hdrs,
        )
        assert p1.status_code == 200
        d1 = p1.json()
        assert d1["profile"]["organisation"] == "New Factory Co"
        assert d1["profile"]["role"] == "manufacturer"
        assert d1["profile"]["requiresApplicationReview"] is True
        assert d1["settingsVersion"] == ver + 1

        # Stale version rejected -> 409
        stale = client.patch(
            "/api/settings/profile",
            json={"fullName": "Stale", "expectedVersion": ver},
            headers=hdrs,
        )
        assert stale.status_code == 409

        # Email change sends OTP and marks emailVerified=False until verified
        def _fake_send(recipient, otp, purpose="EMAIL_VERIFICATION", full_name=None):
            captured_otps.append((recipient, otp))

        new_email = f"new_{uid}@example.com"
        with patch("main.send_email_otp", side_effect=_fake_send):
            p2 = client.patch(
                "/api/settings/profile",
                json={"email": new_email, "expectedVersion": d1["settingsVersion"]},
                headers=hdrs,
            )
        assert p2.status_code == 200
        assert p2.json()["emailVerificationSent"] is True
        assert p2.json()["profile"]["emailVerified"] is False
        assert p2.json()["profile"]["pendingEmail"] == new_email
        # Ensure OTP hash is never leaked in /api/auth/me
        me_res = client.get("/api/auth/me", headers=hdrs).json()
        assert "pendingEmailChallenge" not in me_res
        assert "passwordHash" not in me_res

        # Wrong OTP rejected
        assert client.post("/api/settings/email/verify", json={"otp": "000000" if captured_otps[0][1] != "000000" else "111111"}, headers=hdrs).status_code == 400

        # Valid OTP verifies email
        ok = client.post("/api/settings/email/verify", json={"otp": captured_otps[0][1]}, headers=hdrs)
        assert ok.status_code == 200
        assert ok.json()["profile"]["email"] == new_email
        assert ok.json()["profile"]["emailVerified"] is True
        assert ok.json()["profile"]["pendingEmail"] is None
    finally:
        main.users_db.pop(uid, None)


def test_preferences_security_alerts_locked_change_password_and_support(client):
    uid, _, hdrs = _create_user_and_token("Manufacturer")
    tok2, jti2 = main.create_access_token(uid)
    main.sessions_db[jti2] = uid
    hdrs2 = {"Authorization": f"Bearer {tok2}"}
    try:
        ver = client.get("/api/settings", headers=hdrs).json()["settingsVersion"]
        pref_res = client.patch(
            "/api/settings/preferences",
            json={
                "notifications": {"emailNotifications": False, "securityAlerts": False},
                "preferences": {"language": "Hindi (hi-IN)", "timezone": "UTC", "dateFormat": "YYYY-MM-DD", "appearance": "dark"},
                "expectedVersion": ver,
            },
            headers=hdrs,
        )
        assert pref_res.status_code == 200
        pj = pref_res.json()
        assert pj["notifications"]["emailNotifications"] is False
        # Essential security alerts cannot be disabled
        assert pj["notifications"]["securityAlerts"] is True
        assert pj["preferences"]["language"] == "Hindi (hi-IN)"
        assert pj["preferences"]["appearance"] == "dark"

        # Change password wrong current -> 403
        assert client.post(
            "/api/settings/change-password",
            json={"currentPassword": "WrongPass!99", "newPassword": "NewPass!2345"},
            headers=hdrs,
        ).status_code == 403

        # Change password valid -> revokes other session (hdrs2)
        cp = client.post(
            "/api/settings/change-password",
            json={"currentPassword": "TestPass!234", "newPassword": "NewPass!2345", "revokeOtherSessions": True},
            headers=hdrs,
        )
        assert cp.status_code == 200
        assert client.get("/api/settings", headers=hdrs2).status_code == 401
        assert client.get("/api/settings", headers=hdrs).status_code == 200

        # Support ticket
        sup = client.post(
            "/api/support/ticket",
            json={"subject": "Question on IS 13252", "category": "standards", "description": "Need clarification on test report validity."},
            headers=hdrs,
        )
        assert sup.status_code == 200
        assert sup.json()["ticketId"].startswith("SUP-")
    finally:
        main.users_db.pop(uid, None)
