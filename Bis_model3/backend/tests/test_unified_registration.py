import hashlib
import hmac
import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import main as main_module
from registration_store import RegistrationStore
from security import hash_password
from whatsapp_linking import WhatsAppLinkStore


@pytest.fixture
def reg_env(tmp_path, monkeypatch):
    reg_db = str(tmp_path / "registration.sqlite3")
    wa_db = str(tmp_path / "whatsapp_links.sqlite3")
    reg_store = RegistrationStore(db_path=reg_db)
    wa_store = WhatsAppLinkStore(db_path=wa_db)

    monkeypatch.setattr(main_module, "registration_store", reg_store)
    monkeypatch.setattr(main_module, "whatsapp_link_store", wa_store)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-wa-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-wa-secret")

    orig_users = dict(main_module.users_db)
    orig_apps = list(main_module.applications_db)
    orig_sessions = dict(main_module.sessions_db)

    # Existing legacy verified user (without new flags) + existing WA-linked user
    legacy_id = "usr-legacy-1"
    main_module.users_db[legacy_id] = {
        "id": legacy_id,
        "fullName": "Legacy Manufacturer",
        "email": "legacy@example.com",
        "passwordHash": hash_password("LegacyPass@2026"),
        "phone": "+919800000001",
        "userType": "Manufacturer",
        "organisation": "Legacy Co",
    }
    wa_store.link_verified_user_atomic(legacy_id, "+919800000001")

    monkeypatch.setattr(main_module, "save_state_strict", lambda: None)
    monkeypatch.setattr(main_module, "save_state", lambda: None)

    yield {
        "client": TestClient(main_module.app),
        "reg_store": reg_store,
        "wa_store": wa_store,
        "reg_db": reg_db,
        "wa_db": wa_db,
        "legacy_id": legacy_id,
    }

    main_module.users_db.clear()
    main_module.users_db.update(orig_users)
    main_module.applications_db[:] = orig_apps
    main_module.sessions_db.clear()
    main_module.sessions_db.update(orig_sessions)


def _mock_providers():
    captured = {"email_otp": None, "wa_otp": None}

    def fake_email(recipient, otp, full_name):
        captured["email_otp"] = otp

    async def fake_wa_post(self, url, json=None, headers=None, **kwargs):
        body = json["text"]["body"]
        for tok in body.split():
            if tok.isdigit() and len(tok) == 6:
                captured["wa_otp"] = tok
                break
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"messages": [{"id": "wamid.reg.1"}]}
        return resp

    return (
        captured,
        patch.object(main_module, "send_registration_email_otp", side_effect=fake_email),
        patch("whatsapp_service.httpx.AsyncClient.post", new=fake_wa_post),
    )


def test_full_unified_registration_and_webhook_routing(reg_env):
    client = reg_env["client"]
    captured, email_patch, wa_patch = _mock_providers()

    # 1. Initiate
    r_init = client.post(
        "/api/auth/register/initiate",
        json={
            "fullName": "Asha Patel",
            "companyName": "Patel Electronics",
            "email": "asha@patelelec.example",
            "phoneNumber": "+91 98111 22334",
            "password": "StrongPassword@2026",
        },
    )
    assert r_init.status_code == 200
    init_data = r_init.json()
    reg_id = init_data["registrationId"]
    reg_tok = init_data["registrationToken"]
    assert init_data["emailVerified"] is False
    assert init_data["whatsappVerified"] is False

    # 2. Cannot complete before verification
    assert client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": reg_tok}).status_code == 400
    # 3. Cannot request WhatsApp OTP before Email OTP is verified
    assert client.post("/api/auth/register/whatsapp/request-otp", json={"registrationId": reg_id, "registrationToken": reg_tok}).status_code == 400

    # 4. Request & verify Email OTP
    with email_patch:
        r_e_req = client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": reg_tok})
    assert r_e_req.status_code == 200
    email_otp = captured["email_otp"]
    assert email_otp and email_otp not in json.dumps(r_e_req.json())

    # Verify DB stores only salted hash, not plaintext OTP or plaintext password
    conn = sqlite3.connect(reg_env["reg_db"])
    otp_row = conn.execute("SELECT otp_hash FROM otp_challenges WHERE registration_id = ?", (reg_id,)).fetchone()
    pw_row = conn.execute("SELECT password_hash FROM pending_registrations WHERE registration_id = ?", (reg_id,)).fetchone()
    conn.close()
    assert email_otp not in otp_row[0] and "$" in otp_row[0]
    assert "StrongPassword@2026" not in pw_row[0]

    r_e_ver = client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": reg_tok, "otp": email_otp})
    assert r_e_ver.status_code == 200
    assert r_e_ver.json()["emailVerified"] is True
    assert r_e_ver.json()["whatsappVerified"] is False

    # OTP replay rejected
    assert client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": reg_tok, "otp": email_otp}).status_code == 400

    # Cannot complete without WhatsApp verification
    assert client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": reg_tok}).status_code == 400

    # 5. Request & verify WhatsApp OTP (must be distinct from email OTP)
    with wa_patch:
        r_w_req = client.post("/api/auth/register/whatsapp/request-otp", json={"registrationId": reg_id, "registrationToken": reg_tok})
    assert r_w_req.status_code == 200
    wa_otp = captured["wa_otp"]
    assert wa_otp and wa_otp not in json.dumps(r_w_req.json())

    # Email OTP cannot be used for WhatsApp verification
    if email_otp != wa_otp:
        assert client.post("/api/auth/register/whatsapp/verify", json={"registrationId": reg_id, "registrationToken": reg_tok, "otp": email_otp}).status_code == 400

    r_w_ver = client.post("/api/auth/register/whatsapp/verify", json={"registrationId": reg_id, "registrationToken": reg_tok, "otp": wa_otp})
    assert r_w_ver.status_code == 200
    assert r_w_ver.json()["whatsappVerified"] is True

    # 6. Complete registration -> JWT + active user + WhatsApp link
    r_comp = client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": reg_tok})
    assert r_comp.status_code == 200
    comp_data = r_comp.json()
    assert comp_data["token"]
    new_uid = comp_data["user"]["id"]
    assert comp_data["user"]["emailVerified"] is True
    assert comp_data["user"]["whatsappVerified"] is True

    # WhatsApp link is active for new user
    link = reg_env["wa_store"].get_active_link_by_phone("+919811122334")
    assert link is not None and link["user_id"] == new_uid

    # 7. Webhook routes incoming message from +919811122334 to new_uid
    wh_payload = {
        "object": "whatsapp_business_account",
        "entry": [{"id": "B1", "changes": [{"field": "messages", "value": {"messages": [{"from": "919811122334", "id": f"wamid.{uuid.uuid4().hex}", "timestamp": "1741500000", "text": {"body": "Hi"}, "type": "text"}]}}]}],
    }
    raw = json.dumps(wh_payload).encode("utf-8")
    sig = "sha256=" + hmac.new(b"test-wa-secret", raw, hashlib.sha256).hexdigest()
    with wa_patch:
        r_wh = client.post("/api/webhook/whatsapp", content=raw, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    assert r_wh.status_code == 200
    assert r_wh.json()["accountLinked"] is True
    assert reg_env["wa_store"].get_user_status(new_uid)["lastMessageAt"] is not None


def test_email_cooldown_attempt_limit_expiry_and_smtp_failure(reg_env):
    client = reg_env["client"]
    r_init = client.post(
        "/api/auth/register/initiate",
        json={"fullName": "Test", "companyName": "Co", "email": "cool@example.com", "phoneNumber": "+919811100001", "password": "Password@2026"},
    ).json()
    reg_id, tok = r_init["registrationId"], r_init["registrationToken"]

    # SMTP failure rolls back without marking verified
    with patch.object(main_module, "send_registration_email_otp", side_effect=RuntimeError("SMTP down")):
        r_fail = client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok})
    assert r_fail.status_code == 502
    assert client.get(f"/api/auth/register/status?registrationId={reg_id}&registrationToken={tok}").json()["emailVerified"] is False

    # Retry succeeds and enforces 60s cooldown
    _, email_patch, _ = _mock_providers()
    with email_patch:
        assert client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok}).status_code == 200
        assert client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok}).status_code == 429

    # 5 invalid attempts lock out
    for _ in range(4):
        assert client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": "000000"}).status_code == 400
    assert client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": "000000"}).status_code == 429

    # Expired pending registration -> 410
    conn = sqlite3.connect(reg_env["reg_db"])
    conn.execute("UPDATE pending_registrations SET expires_at = ? WHERE registration_id = ?", (time.time() - 10, reg_id))
    conn.commit()
    conn.close()
    assert client.get(f"/api/auth/register/status?registrationId={reg_id}&registrationToken={tok}").status_code == 200
    assert client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": "123456"}).status_code == 410


def test_duplicate_email_phone_existing_wa_concurrent_and_cross_session(reg_env):
    client = reg_env["client"]

    # Existing email & existing WA number rejected
    assert client.post("/api/auth/register/initiate", json={"fullName": "X", "companyName": "Y", "email": "legacy@example.com", "phoneNumber": "+919822200001", "password": "Password@2026"}).status_code == 409
    assert client.post("/api/auth/register/initiate", json={"fullName": "X", "companyName": "Y", "email": "new@example.com", "phoneNumber": "+919800000001", "password": "Password@2026"}).status_code == 409

    # Concurrent initiation for same phone -> 1 succeeds, 1 gets 409
    def do_init(idx):
        return client.post(
            "/api/auth/register/initiate",
            json={"fullName": f"U{idx}", "companyName": "Co", "email": f"race{idx}@example.com", "phoneNumber": "+919833300001", "password": "Password@2026"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        res = list(pool.map(do_init, [1, 2]))
    assert sorted(res) == [200, 409]

    # Cross-user registration token tampering -> 403
    r_a = client.post("/api/auth/register/initiate", json={"fullName": "A", "companyName": "Co", "email": "a@example.com", "phoneNumber": "+919833300002", "password": "Password@2026"}).json()
    r_b = client.post("/api/auth/register/initiate", json={"fullName": "B", "companyName": "Co", "email": "b@example.com", "phoneNumber": "+919833300003", "password": "Password@2026"}).json()
    assert client.get(f"/api/auth/register/status?registrationId={r_a['registrationId']}&registrationToken={r_b['registrationToken']}").status_code == 403

    # Direct /api/auth/register bypass disabled
    assert client.post("/api/auth/register", json={"fullName": "Z", "email": "z@example.com", "password": "Password@2026", "phone": "", "userType": "Manufacturer", "organisation": "Co"}).status_code == 400

    # Existing legacy verified user can still log in
    assert client.post("/api/auth/login", json={"email": "legacy@example.com", "password": "LegacyPass@2026"}).status_code == 200


def test_smtp_error_classification_and_transaction_recovery(reg_env, monkeypatch):
    import smtplib

    client = reg_env["client"]
    captured, email_patch, wa_patch = _mock_providers()

    r_init = client.post(
        "/api/auth/register/initiate",
        json={
            "fullName": "Recovery Test",
            "companyName": "Recovery Co",
            "email": "recovery@example.com",
            "phoneNumber": "+919844400001",
            "password": "Password@2026",
        },
    ).json()
    reg_id, tok = r_init["registrationId"], r_init["registrationToken"]

    # 1. SMTPAuthenticationError (e.g., 525 Unauthorized IP / invalid credentials) -> 502, email stays unverified
    with patch.object(
        main_module,
        "send_registration_email_otp",
        side_effect=smtplib.SMTPAuthenticationError(525, b"5.7.1 Unauthorized IP address"),
    ):
        r_auth_err = client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok})
    assert r_auth_err.status_code == 502
    assert "authentication or ip authorization" in r_auth_err.json()["detail"].lower()

    # 2. SMTPConnectError -> 502, email stays unverified
    with patch.object(
        main_module,
        "send_registration_email_otp",
        side_effect=smtplib.SMTPConnectError(421, b"Service unavailable"),
    ):
        r_conn_err = client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok})
    assert r_conn_err.status_code == 502
    assert "connect" in r_conn_err.json()["detail"].lower()

    # 3. Retry succeeds after temporary SMTP failure, then verify both OTPs
    with email_patch:
        assert client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok}).status_code == 200
    assert client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": captured["email_otp"]}).status_code == 200

    with wa_patch:
        assert client.post("/api/auth/register/whatsapp/request-otp", json={"registrationId": reg_id, "registrationToken": tok}).status_code == 200
    assert client.post("/api/auth/register/whatsapp/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": captured["wa_otp"]}).status_code == 200

    # 4. Simulate save_state_strict() failure AFTER WhatsApp linking -> must compensate WhatsApp link, user, session, and reopen pending
    monkeypatch.setattr(main_module, "save_state_strict", lambda: (_ for _ in ()).throw(OSError("Disk full")))
    r_fail_comp = client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": tok})
    assert r_fail_comp.status_code == 500
    assert reg_env["wa_store"].get_active_link_by_phone("+919844400001") is None
    assert not any(u.get("email") == "recovery@example.com" for u in main_module.users_db.values())
    assert reg_env["reg_store"].get_status(reg_id)["registrationStatus"] == "pending"

    # 5. Storage recovers -> retry /complete succeeds cleanly with no duplicate accounts
    monkeypatch.setattr(main_module, "save_state_strict", lambda: None)
    r_ok_comp = client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": tok})
    assert r_ok_comp.status_code == 200
    assert r_ok_comp.json()["token"]
    assert reg_env["wa_store"].get_active_link_by_phone("+919844400001") is not None

    # 6. Duplicate completion request rejected (409), no duplicate user
    r_dup_comp = client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": tok})
    assert r_dup_comp.status_code == 409
    assert sum(1 for u in main_module.users_db.values() if u.get("email") == "recovery@example.com") == 1


def test_concurrent_completion_and_crash_recovery(reg_env):
    client = reg_env["client"]
    captured, email_patch, wa_patch = _mock_providers()

    # Setup verified pending registration
    r_init = client.post(
        "/api/auth/register/initiate",
        json={
            "fullName": "Crash Recovery",
            "companyName": "Crash Co",
            "email": "crash@example.com",
            "phoneNumber": "+919855500001",
            "password": "Password@2026",
        },
    ).json()
    reg_id, tok = r_init["registrationId"], r_init["registrationToken"]
    with email_patch:
        client.post("/api/auth/register/email/request-otp", json={"registrationId": reg_id, "registrationToken": tok})
    client.post("/api/auth/register/email/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": captured["email_otp"]})
    with wa_patch:
        client.post("/api/auth/register/whatsapp/request-otp", json={"registrationId": reg_id, "registrationToken": tok})
    client.post("/api/auth/register/whatsapp/verify", json={"registrationId": reg_id, "registrationToken": tok, "otp": captured["wa_otp"]})

    # Simulate process crash after 'activating' + orphaned WA link, before user persisted
    reg_env["reg_store"].claim_for_completion(reg_id)
    reg_env["wa_store"].link_verified_user_atomic("usr-orphan-crash", "+919855500001")

    # On container restart: recover_interrupted_activations() reverts 'activating' -> 'pending'
    recovered = reg_env["reg_store"].recover_interrupted_activations()
    assert recovered == 1

    # Concurrent /complete race -> exactly 1 succeeds (200), 1 gets 409
    def do_complete():
        return client.post("/api/auth/register/complete", json={"registrationId": reg_id, "registrationToken": tok}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: do_complete(), [1, 2]))
    assert sorted(codes) == [200, 409]
    active_link = reg_env["wa_store"].get_active_link_by_phone("+919855500001")
    assert active_link is not None
    assert active_link["user_id"] != "usr-orphan-crash"
    assert active_link["user_id"] in main_module.users_db
