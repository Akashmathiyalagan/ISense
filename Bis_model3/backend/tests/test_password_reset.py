from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, parse_qs

import main


def setup_reset_environment(monkeypatch, tmp_path):
    token_file = tmp_path / "password_reset_tokens.json"

    main.password_reset_tokens.clear()
    monkeypatch.setattr(main, "RESET_TOKENS_FILE", str(token_file))
    monkeypatch.setattr(main, "RESET_RATE_LIMIT_DB", str(tmp_path / "password_reset_rate_limits.sqlite3"))
    monkeypatch.setattr(main, "save_state_strict", lambda: None)
    monkeypatch.setenv("FRONTEND_URL", "https://isense.example.test")

    sent_emails = []

    def fake_send_email(recipient, reset_url):
        sent_emails.append({
            "recipient": recipient,
            "reset_url": reset_url,
        })

    monkeypatch.setattr(main, "send_password_reset_email", fake_send_email)
    return sent_emails


def request_reset(client, email):
    return client.post(
        "/api/auth/forgot-password",
        json={"email": email},
    )


def extract_token(sent_emails):
    assert len(sent_emails) == 1
    query = parse_qs(urlparse(sent_emails[0]["reset_url"]).query)
    return query["token"][0]


def test_forgot_password_uses_generic_response(
    client, register_user, monkeypatch, tmp_path
):
    sent_emails = setup_reset_environment(monkeypatch, tmp_path)
    account = register_user()
    email = account["user"]["email"]

    unknown = request_reset(client, "unknown@example.test")
    assert unknown.status_code == 200

    known = request_reset(client, email)

    assert known.status_code == 200
    assert known.json() == unknown.json()
    assert len(sent_emails) == 1
    assert sent_emails[0]["recipient"] == email


def test_reset_rejects_expired_and_reused_tokens(
    client, register_user, monkeypatch, tmp_path
):
    setup_reset_environment(monkeypatch, tmp_path)
    account = register_user()
    user_id = account["user"]["id"]

    expired_token = "expired-test-token"
    import hashlib

    expired_hash = hashlib.sha256(expired_token.encode()).hexdigest()
    main.password_reset_tokens[expired_hash] = {
        "userId": user_id,
        "expiresAt": (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        ).isoformat(),
    }

    expired = client.post(
        "/api/auth/reset-password",
        json={
            "token": expired_token,
            "newPassword": "NewPassword@2026!",
        },
    )
    assert expired.status_code == 400

    assert expired_hash not in main.password_reset_tokens

    invalid = client.post(
        "/api/auth/reset-password",
        json={
            "token": "not-a-valid-token",
            "newPassword": "NewPassword@2026!",
        },
    )
    assert invalid.status_code == 400


def test_valid_reset_changes_password_invalidates_session_and_is_single_use(
    client, register_user, monkeypatch, tmp_path
):
    sent_emails = setup_reset_environment(monkeypatch, tmp_path)
    account = register_user()
    user = account["user"]
    old_headers = account["headers"]

    request = request_reset(client, user["email"])
    assert request.status_code == 200

    token = extract_token(sent_emails)
    new_password = "NewStrongPassword@2026!"

    reset = client.post(
        "/api/auth/reset-password",
        json={"token": token, "newPassword": new_password},
    )
    assert reset.status_code == 200

    old_session = client.get("/api/auth/me", headers=old_headers)
    assert old_session.status_code == 401

    old_login = client.post(
        "/api/auth/login",
        json={
            "email": user["email"],
            "password": "TestPassword@2026!",
        },
    )
    assert old_login.status_code == 401

    new_login = client.post(
        "/api/auth/login",
        json={
            "email": user["email"],
            "password": new_password,
        },
    )
    assert new_login.status_code == 200

    reused = client.post(
        "/api/auth/reset-password",
        json={"token": token, "newPassword": "AnotherPassword@2026!"},
    )
    assert reused.status_code == 400


def test_failed_database_save_restores_password_session_and_reset_token(
    client, register_user, monkeypatch, tmp_path
):
    import hashlib

    sent_emails = setup_reset_environment(monkeypatch, tmp_path)
    account = register_user()
    user = account["user"]
    old_headers = account["headers"]

    request = request_reset(client, user["email"])
    assert request.status_code == 200

    token = extract_token(sent_emails)
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    def fail_database_save():
        raise OSError("Simulated database write failure")

    monkeypatch.setattr(main, "save_state_strict", fail_database_save)

    response = client.post(
        "/api/auth/reset-password",
        json={
            "token": token,
            "newPassword": "NewStrongPassword@2026!",
        },
    )

    assert response.status_code == 503
    assert token_hash in main.password_reset_tokens

    # The previous session must remain valid.
    session_response = client.get("/api/auth/me", headers=old_headers)
    assert session_response.status_code == 200

    # The old password must still work.
    old_login = client.post(
        "/api/auth/login",
        json={
            "email": user["email"],
            "password": "TestPassword@2026!",
        },
    )
    assert old_login.status_code == 200

    # The new password must not have been applied.
    new_login = client.post(
        "/api/auth/login",
        json={
            "email": user["email"],
            "password": "NewStrongPassword@2026!",
        },
    )
    assert new_login.status_code == 401

def test_password_reset_email_limit_is_three(monkeypatch, tmp_path):
    setup_reset_environment(monkeypatch, tmp_path)

    results = [
        main.allow_password_reset_request("limit@example.test", "203.0.113.10")
        for _ in range(4)
    ]

    assert results == [True, True, True, False]


def test_password_reset_ip_limit_is_ten(monkeypatch, tmp_path):
    setup_reset_environment(monkeypatch, tmp_path)

    results = [
        main.allow_password_reset_request(
            f"user{i}@example.test",
            "203.0.113.20",
        )
        for i in range(11)
    ]

    assert results == [True] * 10 + [False]

