import hashlib
import hmac
import json


def test_production_webhook_rejects_missing_app_secret(
    client, monkeypatch
):
    import main

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)

    response = client.post(
        "/api/webhook/whatsapp",
        json={"object": "whatsapp_business_account", "entry": []}
    )

    assert response.status_code == 503


def test_webhook_rejects_missing_signature_when_secret_configured(
    client, monkeypatch
):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")

    response = client.post(
        "/api/webhook/whatsapp",
        json={"object": "whatsapp_business_account", "entry": []}
    )

    assert response.status_code == 401


def test_webhook_rejects_invalid_signature(
    client, monkeypatch
):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")

    payload = {"object": "whatsapp_business_account", "entry": []}
    raw_body = json.dumps(payload).encode("utf-8")

    response = client.post(
        "/api/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": "sha256=" + ("0" * 64)
        }
    )

    assert response.status_code == 403


def test_webhook_accepts_valid_signature(
    client, monkeypatch
):
    monkeypatch.setenv("APP_ENV", "test")
    secret = "test-app-secret"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", secret)

    payload = {"object": "whatsapp_business_account", "entry": []}
    raw_body = json.dumps(payload).encode("utf-8")

    signature = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256
    ).hexdigest()

    response = client.post(
        "/api/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": f"sha256={signature}"
        }
    )

    assert response.status_code == 200
