import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main
import notification_orchestrator as orch
from db.database import get_database_url, get_db
from db.repository import PostgresRepository


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user_and_token(
    role: str = "Manufacturer",
    notif_prefs: dict | None = None,
):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    with main.state_lock:
        main.users_db[uid] = {
            "id": uid,
            "fullName": "MC Notify User",
            "email": email,
            "passwordHash": main.hash_password("TestPass!234"),
            "phone": "+919876543210",
            "userType": role,
            "role": role.lower().replace(" ", "_"),
            "organisation": "MC QA Org",
            "emailVerified": True,
            "whatsappVerified": True,
            "accountStatus": "active",
            "notificationPreferences": notif_prefs or {},
        }
        token, jti = main.create_access_token(uid)
        main.sessions_db[jti] = uid
        main.save_state_strict()
    return uid, email, {"Authorization": f"Bearer {token}"}


def _cleanup_user(uid: str):
    with main.state_lock:
        main.users_db.pop(uid, None)
        for jti in [k for k, v in main.sessions_db.items() if v == uid]:
            main.sessions_db.pop(jti, None)
    if get_database_url():
        with get_db() as s:
            s.execute(text("DELETE FROM organisation_memberships WHERE user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM notification_deliveries WHERE recipient_user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM push_subscriptions WHERE user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM user_notifications WHERE recipient_user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM user_sessions WHERE user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})


def test_policy_priority_and_consent_matrix():
    assert orch.classify_event_priority("security_alert") == "critical"
    assert orch.classify_event_priority("document_rejected") == "critical"
    assert orch.classify_event_priority("application_assigned") == "important"
    assert orch.classify_event_priority("document_uploaded") == "routine"

    user = {
        "id": "u1",
        "email": "u1@example.com",
        "notificationPreferences": {
            "emailNotifications": True,
            "whatsappNotifications": True,
            "whatsappOptIn": False,  # No explicit opt-in
            "desktopNotifications": True,
        },
    }
    wa_link = {"verified": True, "e164": "+919876543210"}

    # Without whatsappOptIn, whatsapp must stay False
    dec_important = orch.evaluate_channel_eligibility(
        user=user, wa_link=wa_link, event_type="application_assigned", priority="important"
    )
    assert dec_important["email"] is True
    assert dec_important["desktop_foreground"] is True
    assert dec_important["whatsapp"] is False

    # With whatsappOptIn + verified link, whatsapp becomes True
    user["notificationPreferences"]["whatsappOptIn"] = True
    dec_wa = orch.evaluate_channel_eligibility(
        user=user, wa_link=wa_link, event_type="document_rejected", priority="critical"
    )
    assert dec_wa["whatsapp"] is True

    # Routine notifications stay in-app only
    dec_routine = orch.evaluate_channel_eligibility(
        user=user, wa_link=wa_link, event_type="document_uploaded", priority="routine"
    )
    assert dec_routine["in_app"] is True
    assert dec_routine["email"] is False
    assert dec_routine["whatsapp"] is False
    assert dec_routine["desktop_foreground"] is False


def test_settings_preferences_and_capabilities_endpoints(client):
    uid, _, hdrs = _create_user_and_token("Manufacturer")
    try:
        res = client.get("/api/settings", headers=hdrs)
        assert res.status_code == 200
        body = res.json()
        assert "notificationCapabilities" in body
        assert body["notifications"]["securityAlerts"] is True

        cap = client.get("/api/notifications/capabilities", headers=hdrs)
        assert cap.status_code == 200
        assert "emailConfigured" in cap.json()
        assert "webPushConfigured" in cap.json()

        ver = body["settingsVersion"]
        upd = client.patch(
            "/api/settings/preferences",
            headers=hdrs,
            json={
                "expectedVersion": ver,
                "notifications": {
                    "inAppNotifications": True,
                    "emailNotifications": True,
                    "whatsappNotifications": True,
                    "whatsappOptIn": True,
                    "desktopNotifications": True,
                    "criticalNotifications": True,
                    "importantNotifications": True,
                    "routineNotifications": False,
                    "securityAlerts": False,  # Must be forced back to True
                },
            },
        )
        assert upd.status_code == 200
        n = upd.json()["notifications"]
        assert n["whatsappOptIn"] is True
        assert n["routineNotifications"] is False
        assert n["securityAlerts"] is True
    finally:
        _cleanup_user(uid)


def test_email_outbox_idempotency_dispatch_and_retry(client):
    if not get_database_url():
        pytest.skip("PostgreSQL required")
    uid, email, _ = _create_user_and_token(
        "Manufacturer",
        notif_prefs={"emailNotifications": True, "whatsappNotifications": False},
    )
    sent_calls = []

    def fake_smtp_ok(recipient, subject, plain, html=None):
        sent_calls.append((recipient, subject))

    def fake_smtp_fail(recipient, subject, plain, html=None):
        raise ConnectionError("Simulated transient SMTP failure")

    try:
        with patch.dict(
            os.environ,
            {
                "SMTP_HOST": "smtp.test.local",
                "SMTP_PORT": "587",
                "SMTP_USERNAME": "mailer",
                "SMTP_PASSWORD": "secret",
                "SMTP_FROM_EMAIL": "no-reply@test.local",
            },
        ):
            ev_id = f"ev-{uuid.uuid4().hex[:8]}"
            with patch.object(main, "send_transactional_email", side_effect=fake_smtp_fail):
                n1 = main._emit_user_notification(
                    recipient_user_id=uid,
                    event_type="document_rejected",
                    title="Document Rejected",
                    message="Please upload a valid test report.",
                    link_url="/applications/APP-1",
                    idempotency_key=ev_id,
                    application_id="APP-1",
                )
                # Duplicate call with same idempotency_key must not create duplicate outbox rows
                n2 = main._emit_user_notification(
                    recipient_user_id=uid,
                    event_type="document_rejected",
                    title="Document Rejected",
                    message="Please upload a valid test report.",
                    link_url="/applications/APP-1",
                    idempotency_key=ev_id,
                    application_id="APP-1",
                )
                assert n1 and n2 and n1["id"] == n2["id"]

                # First dispatch fails -> RETRY_SCHEDULED
                res1 = asyncio.run(orch.process_pending_deliveries(email_sender=fake_smtp_fail, batch_size=20))
                assert res1["retried"] >= 1

                with get_db() as s:
                    rows = PostgresRepository.list_deliveries_admin_tx(s, recipient_user_id=uid, channel="email")
                    assert len(rows) == 1
                    assert rows[0]["status"] == "RETRY_SCHEDULED"
                    assert rows[0]["attemptCount"] == 1
                    # Fast-forward next_retry_at to now for second attempt
                    s.execute(
                        text("UPDATE notification_deliveries SET next_retry_at = :now WHERE id = :id"),
                        {"now": datetime.now(timezone.utc) - timedelta(seconds=1), "id": rows[0]["id"]},
                    )

                # Second dispatch succeeds -> SENT_TO_PROVIDER (not DELIVERED prematurely)
                res2 = asyncio.run(orch.process_pending_deliveries(email_sender=fake_smtp_ok, batch_size=20))
                assert res2["sent"] >= 1
                assert any(r[0] == email for r in sent_calls)

                with get_db() as s:
                    rows = PostgresRepository.list_deliveries_admin_tx(s, recipient_user_id=uid, channel="email")
                    assert rows[0]["status"] == "SENT_TO_PROVIDER"
                    assert rows[0]["providerResponseCategory"] == "SMTP_ACCEPTED"
    finally:
        _cleanup_user(uid)


def test_whatsapp_template_dispatch_and_webhook_status_update(client):
    if not get_database_url():
        pytest.skip("PostgreSQL required")
    uid, _, _ = _create_user_and_token(
        "Manufacturer",
        notif_prefs={"emailNotifications": False, "whatsappNotifications": True, "whatsappOptIn": True},
    )
    try:
        ev_id = f"ev-wa-{uuid.uuid4().hex[:8]}"
        wamid = f"wamid.{uuid.uuid4().hex[:12]}"
        wa_link = {"verified": True, "e164": "+919876543210"}
        with (
            patch.object(main.whatsapp_link_store, "get_user_status", return_value=wa_link),
            patch.object(orch.whatsapp_client, "is_configured", return_value=True),
            patch.dict(os.environ, {"WHATSAPP_NOTIFY_TEMPLATE_NAME": "isense_bis_update"}),
            patch.object(
                orch.whatsapp_client,
                "send_template_message",
                new=AsyncMock(return_value={"success": True, "message_id": wamid, "response_category": "META_ACCEPTED"}),
            ),
        ):
            n = main._emit_user_notification(
                recipient_user_id=uid,
                event_type="application_assigned",
                title="Application Assigned",
                message="Reviewer assigned to your application.",
                link_url="/applications/APP-2",
                idempotency_key=ev_id,
                application_id="APP-2",
            )
            assert n is not None
            stats = asyncio.run(orch.process_pending_deliveries(email_sender=lambda *a: None, batch_size=20))
            assert stats["sent"] >= 1

        with get_db() as s:
            rows = PostgresRepository.list_deliveries_admin_tx(s, recipient_user_id=uid, channel="whatsapp")
            assert len(rows) == 1
            assert rows[0]["status"] == "SENT_TO_PROVIDER"
            assert rows[0]["providerRef"] == wamid

            # Simulate Meta webhook delivered status update
            updated = PostgresRepository.update_delivery_status_by_provider_ref_tx(
                s,
                channel="whatsapp",
                provider_ref=wamid,
                status="DELIVERED",
                provider_response_category="META_DELIVERED",
            )
            assert updated is not None
            assert updated["status"] == "DELIVERED"
    finally:
        _cleanup_user(uid)


def test_push_subscription_crud_and_rls_and_admin_rbac(client):
    if not get_database_url():
        pytest.skip("PostgreSQL required")
    u1, _, hdrs1 = _create_user_and_token("Manufacturer")
    u2, _, hdrs2 = _create_user_and_token("Manufacturer")
    adm, _, hdrs_adm = _create_user_and_token("Admin")
    try:
        # Register push subscription for u1
        sub_res = client.post(
            "/api/notifications/push-subscriptions",
            headers=hdrs1,
            json={
                "endpoint": f"https://push.example.com/sub/{uuid.uuid4().hex}",
                "keys": {"p256dh": "test_p256dh_key", "auth": "test_auth_key"},
            },
        )
        assert sub_res.status_code == 200
        assert sub_res.json()["subscription"]["active"] is True

        # RLS check: u2 cannot see u1's push_subscriptions or notification_deliveries
        with get_db() as s:
            s.execute(text("SET LOCAL ROLE isense_app"))
            s.execute(text("SELECT set_config('app.current_user_id', :uid, true)"), {"uid": u2})
            s.execute(text("SELECT set_config('app.current_role', 'manufacturer', true)"))
            subs_for_u2 = s.execute(text("SELECT id FROM push_subscriptions WHERE user_id = :u1"), {"u1": u1}).all()
            assert subs_for_u2 == []

        # Admin diagnostics RBAC: Manufacturer denied (403), Admin allowed (200)
        assert client.get("/api/admin/notifications/deliveries", headers=hdrs1).status_code == 403
        adm_res = client.get("/api/admin/notifications/deliveries", headers=hdrs_adm)
        assert adm_res.status_code == 200
        assert "deliveries" in adm_res.json()
        assert "capabilities" in adm_res.json()

        # Logout / delete removes u1's subscription
        del_res = client.delete("/api/notifications/push-subscriptions", headers=hdrs1)
        assert del_res.status_code == 200
        assert del_res.json()["deactivated"] >= 1
    finally:
        _cleanup_user(u1)
        _cleanup_user(u2)
        _cleanup_user(adm)
