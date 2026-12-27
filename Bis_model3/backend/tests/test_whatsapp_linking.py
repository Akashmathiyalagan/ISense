import hashlib
import hmac
import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import main as main_module
from security import create_access_token
from whatsapp_linking import WhatsAppLinkStore, normalize_e164_phone, mask_e164_phone


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_path = str(tmp_path / "whatsapp_links.sqlite3")
    store = WhatsAppLinkStore(db_path=db_path)
    monkeypatch.setattr(main_module, "whatsapp_link_store", store)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-wa-token-secret")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-wa-app-secret")

    # Isolated users and applications in memory for this test
    orig_users = dict(main_module.users_db)
    orig_apps = list(main_module.applications_db)

    u1_id = "usr-wa-test-1"
    u2_id = "usr-wa-test-2"
    main_module.users_db[u1_id] = {
        "id": u1_id,
        "fullName": "User One",
        "email": "user1-wa@example.com",
        "role": "applicant",
        "organisation": "Org One",
    }
    main_module.users_db[u2_id] = {
        "id": u2_id,
        "fullName": "User Two",
        "email": "user2-wa@example.com",
        "role": "applicant",
        "organisation": "Org Two",
    }
    main_module.applications_db.extend([
        {
            "id": "APP-WA-1",
            "userId": u1_id,
            "productName": "User1 Smart LED Bulb",
            "standardCode": "IS 16102 (Part 1) : 2012",
            "status": "In Progress",
        },
        {
            "id": "APP-WA-2",
            "userId": u2_id,
            "productName": "User2 Secret Prototype Helmet",
            "standardCode": "IS 4151 : 2020",
            "status": "In Progress",
        },
    ])

    u1_token, u1_sid = create_access_token(u1_id)
    u2_token, u2_sid = create_access_token(u2_id)
    orig_sessions = dict(main_module.sessions_db)
    main_module.sessions_db[u1_sid] = u1_id
    main_module.sessions_db[u2_sid] = u2_id

    yield {
        "client": TestClient(main_module.app),
        "store": store,
        "db_path": db_path,
        "u1_id": u1_id,
        "u2_id": u2_id,
        "u1_token": u1_token,
        "u2_token": u2_token,
    }

    main_module.sessions_db.clear()
    main_module.sessions_db.update(orig_sessions)

    main_module.users_db.clear()
    main_module.users_db.update(orig_users)
    main_module.applications_db[:] = orig_apps


def _mock_meta_send():
    captured = {}

    async def fake_post(self, url, json=None, headers=None, **kwargs):
        captured["payload"] = json
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"messages": [{"id": "wamid.otp.1"}]}
        return resp

    return captured, patch("whatsapp_service.httpx.AsyncClient.post", new=fake_post)


def _extract_otp_from_payload(captured):
    body = captured["payload"]["text"]["body"]
    for token in body.split():
        if token.isdigit() and len(token) == 6:
            return token
    raise AssertionError(f"6-digit OTP not found in {body}")


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_e164_normalization_and_masking():
    assert normalize_e164_phone("+91 98765-43210") == "+919876543210"
    assert normalize_e164_phone("00919876543210") == "+919876543210"
    assert normalize_e164_phone("919876543210") == "+919876543210"
    assert mask_e164_phone("+919876543210") == "+91 ******3210"
    with pytest.raises(Exception):
        normalize_e164_phone("123")


def test_successful_linking_and_no_otp_leakage(isolated_env):
    client = isolated_env["client"]
    h1 = {"Authorization": f"Bearer {isolated_env['u1_token']}"}
    captured, patcher = _mock_meta_send()

    with patcher:
        r_req = client.post(
            "/api/whatsapp/link/request-otp",
            json={"phoneNumber": "+91 98765 43210"},
            headers=h1,
        )
    assert r_req.status_code == 200
    req_data = r_req.json()
    otp = _extract_otp_from_payload(captured)
    assert otp not in json.dumps(req_data)
    assert "test-wa-token-secret" not in json.dumps(req_data)

    # Verify DB stores only salted PBKDF2 hash, never plaintext OTP
    conn = sqlite3.connect(isolated_env["db_path"])
    row = conn.execute("SELECT otp_hash FROM whatsapp_otp_challenges").fetchone()
    conn.close()
    assert row is not None
    assert otp not in row[0]
    assert "$" in row[0]

    r_ver = client.post(
        "/api/whatsapp/link/verify",
        json={"phoneNumber": "+919876543210", "otp": otp},
        headers=h1,
    )
    assert r_ver.status_code == 200
    ver_data = r_ver.json()
    assert ver_data["status"] == "connected"
    assert ver_data["verified"] is True
    assert ver_data["maskedPhone"] == "+91 ******3210"
    assert ver_data["linkedAt"] is not None


def test_invalid_otp_and_attempt_limit(isolated_env):
    client = isolated_env["client"]
    h1 = {"Authorization": f"Bearer {isolated_env['u1_token']}"}
    _, patcher = _mock_meta_send()
    with patcher:
        assert client.post("/api/whatsapp/link/request-otp", json={"phoneNumber": "+919876500001"}, headers=h1).status_code == 200

    for i in range(4):
        r = client.post("/api/whatsapp/link/verify", json={"phoneNumber": "+919876500001", "otp": "000000"}, headers=h1)
        assert r.status_code == 400
        assert "remaining" in r.json()["detail"].lower()

    r5 = client.post("/api/whatsapp/link/verify", json={"phoneNumber": "+919876500001", "otp": "000000"}, headers=h1)
    assert r5.status_code == 429


def test_expired_otp_rejected(isolated_env):
    store = isolated_env["store"]
    client = isolated_env["client"]
    h1 = {"Authorization": f"Bearer {isolated_env['u1_token']}"}
    ch = store.create_otp_challenge(isolated_env["u1_id"], "+919876500002")

    conn = sqlite3.connect(isolated_env["db_path"])
    conn.execute("UPDATE whatsapp_otp_challenges SET expires_at = ? WHERE id = ?", (time.time() - 10, ch["challengeId"]))
    conn.commit()
    conn.close()

    r = client.post("/api/whatsapp/link/verify", json={"phoneNumber": "+919876500002", "otp": ch["otp"]}, headers=h1)
    assert r.status_code == 400
    assert "expired" in r.json()["detail"].lower()


def test_number_already_linked_to_another_account_and_unlink_relink(isolated_env):
    client = isolated_env["client"]
    h1 = {"Authorization": f"Bearer {isolated_env['u1_token']}"}
    h2 = {"Authorization": f"Bearer {isolated_env['u2_token']}"}
    captured, patcher = _mock_meta_send()

    with patcher:
        client.post("/api/whatsapp/link/request-otp", json={"phoneNumber": "+919876500003"}, headers=h1)
        otp1 = _extract_otp_from_payload(captured)
    assert client.post("/api/whatsapp/link/verify", json={"phoneNumber": "+919876500003", "otp": otp1}, headers=h1).status_code == 200

    # User 2 cannot request OTP for User 1's active number
    r_conflict = client.post("/api/whatsapp/link/request-otp", json={"phoneNumber": "+919876500003"}, headers=h2)
    assert r_conflict.status_code == 409

    # User 1 disconnects -> User 2 can now link it
    assert client.delete("/api/whatsapp/link", headers=h1).json()["status"] == "not_connected"
    with patcher:
        assert client.post("/api/whatsapp/link/request-otp", json={"phoneNumber": "+919876500003"}, headers=h2).status_code == 200
        otp2 = _extract_otp_from_payload(captured)
    assert client.post("/api/whatsapp/link/verify", json={"phoneNumber": "+919876500003", "otp": otp2}, headers=h2).status_code == 200


def test_simultaneous_linking_attempts_same_number(isolated_env):
    store = isolated_env["store"]
    phone = "+919876500004"
    ch1 = store.create_otp_challenge(isolated_env["u1_id"], phone)
    ch2 = store.create_otp_challenge(isolated_env["u2_id"], phone)

    def attempt(uid, otp):
        try:
            store.verify_otp(uid, phone, otp)
            return "ok"
        except Exception as exc:
            return getattr(exc, "status_code", 500)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, isolated_env["u1_id"], ch1["otp"])
        f2 = pool.submit(attempt, isolated_env["u2_id"], ch2["otp"])
        results = [f1.result(), f2.result()]

    assert results.count("ok") == 1
    assert results.count(409) == 1


def test_webhook_routing_linked_unlinked_and_cross_user_isolation(isolated_env):
    client = isolated_env["client"]
    store = isolated_env["store"]
    ch = store.create_otp_challenge(isolated_env["u1_id"], "+919876500005")
    store.verify_otp(isolated_env["u1_id"], "+919876500005", ch["otp"])

    def send_webhook(from_wa, text):
        payload = {
            "object": "whatsapp_business_account",
            "entry": [{
                "id": "BIZ_1",
                "changes": [{
                    "field": "messages",
                    "value": {
                        "messaging_product": "whatsapp",
                        "messages": [{
                            "from": from_wa,
                            "id": f"wamid.{uuid.uuid4().hex}",
                            "timestamp": "1741500000",
                            "text": {"body": text},
                            "type": "text",
                        }]
                    }
                }]
            }]
        }
        raw = json.dumps(payload).encode("utf-8")
        return client.post(
            "/api/webhook/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": _sign(raw, "test-wa-app-secret"),
            },
        )

    _, patcher = _mock_meta_send()
    with patcher:
        # 1. Unlinked number asking private account query is rejected safely
        r_unlinked_priv = send_webhook("919999900000", "What is the status of my application?")
        assert r_unlinked_priv.status_code == 200
        assert r_unlinked_priv.json()["status"] == "rejected_unlinked"
        assert r_unlinked_priv.json()["accountLinked"] is False

        # 2. Linked number routes to User 1's context and updates last_message_at
        with patch.object(main_module.conversational_assistant, "process_turn", wraps=main_module.conversational_assistant.process_turn) as spy_turn:
            r_linked = send_webhook("919876500005", "Which standard applies to my LED bulb?")
            assert r_linked.status_code == 200
            assert r_linked.json()["accountLinked"] is True
            _, kwargs = spy_turn.call_args
            assert kwargs["user_id"] == isolated_env["u1_id"]
            assert kwargs["application_context"]["applicationId"] == "APP-WA-1"
            assert "APP-WA-2" not in json.dumps(kwargs["application_context"])

    status_after = store.get_user_status(isolated_env["u1_id"])
    assert status_after["lastMessageAt"] is not None


def test_unauthenticated_linking_endpoints_rejected(isolated_env):
    client = isolated_env["client"]
    assert client.get("/api/whatsapp/link").status_code == 401
    assert client.post("/api/whatsapp/link/request-otp", json={"phoneNumber": "+919876543210"}).status_code == 401
    assert client.post("/api/whatsapp/link/verify", json={"phoneNumber": "+919876543210", "otp": "123456"}).status_code == 401
    assert client.delete("/api/whatsapp/link").status_code == 401
