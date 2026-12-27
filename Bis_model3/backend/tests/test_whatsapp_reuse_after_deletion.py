import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main
from db.database import get_database_url, get_db


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user_and_headers(
    *,
    email: str,
    phone: str,
    password: str = "ValidPass@2026",
    account_status: str = "active",
    email_verified: bool = True,
    whatsapp_verified: bool = True,
):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    norm_email = email.strip().lower()
    with main.state_lock:
        main.users_db[uid] = {
            "id": uid,
            "fullName": "WA Reuse User",
            "email": norm_email,
            "passwordHash": main.hash_password(password),
            "phone": phone,
            "userType": "Manufacturer",
            "role": "manufacturer",
            "organisation": "WA Reuse Org",
            "emailVerified": email_verified,
            "whatsappVerified": whatsapp_verified,
            "accountStatus": account_status,
        }
        tok, jti = main.create_access_token(uid)
        main.sessions_db[jti] = uid
        main.save_state_strict()
    return uid, {"Authorization": f"Bearer {tok}"}


def _cleanup_all(uid: str | None = None, email: str | None = None, phone: str | None = None):
    if uid:
        with main.state_lock:
            main.users_db.pop(uid, None)
            for jti in [k for k, v in main.sessions_db.items() if v == uid]:
                main.sessions_db.pop(jti, None)
    if get_database_url():
        with get_db() as s:
            if uid:
                s.execute(text("DELETE FROM whatsapp_otp_challenges WHERE user_id = :u"), {"u": uid})
                s.execute(text("DELETE FROM whatsapp_links WHERE user_id = :u"), {"u": uid})
                s.execute(text("DELETE FROM organisation_memberships WHERE user_id = :u"), {"u": uid})
                s.execute(text("DELETE FROM user_sessions WHERE user_id = :u"), {"u": uid})
                s.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
            if phone:
                s.execute(text("DELETE FROM whatsapp_links WHERE phone_number = :p"), {"p": phone})
                s.execute(text("DELETE FROM pending_registrations WHERE normalised_phone_number = :p"), {"p": phone})
            if email:
                s.execute(text("DELETE FROM pending_registrations WHERE email = :e"), {"e": email.strip().lower()})


def test_reregister_after_deleting_unverified_and_deleted_accounts_and_tombstones(client):
    email = f"wareuse_{uuid.uuid4().hex[:8]}@example.com"
    phone = f"+9198{uuid.uuid4().int % 10**8:08d}"
    new_uid = None
    try:
        # 1. Create an unverified account (email verified, WA pending) with pending WA link
        uid_unv, _ = _create_user_and_headers(
            email=email,
            phone=phone,
            account_status="pending_verification",
            email_verified=True,
            whatsapp_verified=False,
        )
        main.whatsapp_link_store.create_otp_challenge(uid_unv, phone)

        # 2. Delete the unverified account cleanly (releases pending WA link + preserves tombstone)
        main._execute_account_deletion(uid_unv, email, phone)
        assert main.registration_store.is_user_deleted(uid_unv) is True
        assert main.whatsapp_link_store.get_active_link_by_phone(phone) is None

        # 3. Re-register with the same email & WhatsApp number and complete OTP + activation
        r_init = client.post(
            "/api/auth/register/initiate",
            json={
                "fullName": "WA Reuse User 2",
                "companyName": "WA Reuse Org",
                "email": email,
                "phoneNumber": phone,
                "password": "ValidPass@2026",
            },
        )
        assert r_init.status_code == 200
        reg_id = r_init.json()["registrationId"]
        reg_tok = r_init.json()["registrationToken"]

        em_issued = main.registration_store.issue_otp(reg_id, "EMAIL_VERIFICATION")
        assert client.post(
            "/api/auth/register/email/verify",
            json={"registrationId": reg_id, "registrationToken": reg_tok, "otp": em_issued["otp"]},
        ).status_code == 200

        wa_issued = main.registration_store.issue_otp(reg_id, "WHATSAPP_VERIFICATION")
        assert client.post(
            "/api/auth/register/whatsapp/verify",
            json={"registrationId": reg_id, "registrationToken": reg_tok, "otp": wa_issued["otp"]},
        ).status_code == 200

        r_comp = client.post(
            "/api/auth/register/complete",
            json={"registrationId": reg_id, "registrationToken": reg_tok},
        )
        assert r_comp.status_code == 200, r_comp.text
        new_uid = r_comp.json()["user"]["id"]
        assert main.whatsapp_link_store.get_active_link_by_phone(phone)["user_id"] == new_uid
        # Tombstone for previously deleted user remains intact
        assert main.registration_store.is_user_deleted(uid_unv) is True
    finally:
        _cleanup_all(uid=new_uid, email=email, phone=phone)


def test_active_user_number_protected_while_orphaned_link_from_failed_cleanup_released(client):
    active_email = f"act_{uuid.uuid4().hex[:8]}@example.com"
    active_phone = f"+9197{uuid.uuid4().int % 10**8:08d}"
    del_email = f"delorphan_{uuid.uuid4().hex[:8]}@example.com"
    del_phone = f"+9196{uuid.uuid4().int % 10**8:08d}"
    reused_email = f"reused_{uuid.uuid4().hex[:8]}@example.com"

    uid_active, _ = _create_user_and_headers(email=active_email, phone=active_phone)
    main.whatsapp_link_store.link_verified_user_atomic(uid_active, active_phone)

    uid_del, hdrs_del = _create_user_and_headers(email=del_email, phone=del_phone)
    main.whatsapp_link_store.link_verified_user_atomic(uid_del, del_phone)

    try:
        # 1. Active user's number cannot be claimed by another registration
        r_block = client.post(
            "/api/auth/register/initiate",
            json={
                "fullName": "Attacker",
                "companyName": "Other Org",
                "email": f"other_{uuid.uuid4().hex[:8]}@example.com",
                "phoneNumber": active_phone,
                "password": "ValidPass@2026",
            },
        )
        assert r_block.status_code == 409
        assert main.whatsapp_link_store.release_if_owner_inactive(active_phone, main._is_whatsapp_owner_active) is False
        assert main.whatsapp_link_store.get_active_link_by_phone(active_phone)["user_id"] == uid_active

        # 2. Simulate deletion where delete_user_data fails -> user deleted/tombstoned, link orphaned
        with patch.object(main.whatsapp_link_store, "delete_user_data", side_effect=RuntimeError("Transient DB error")):
            r_del = client.request(
                "DELETE",
                "/api/auth/account",
                headers=hdrs_del,
                json={"password": "ValidPass@2026", "confirmation": "DELETE"},
            )
            assert r_del.status_code == 200

        # Orphaned link still exists in DB, owned by deleted uid_del
        assert main.whatsapp_link_store.get_active_link_by_phone(del_phone) is not None

        # 3. Re-registering with del_phone safely releases ONLY uid_del's orphaned mapping and succeeds
        r_reuse = client.post(
            "/api/auth/register/initiate",
            json={
                "fullName": "Reused User",
                "companyName": "Reuse Org",
                "email": reused_email,
                "phoneNumber": del_phone,
                "password": "ValidPass@2026",
            },
        )
        assert r_reuse.status_code == 200
        # Active user's mapping remains untouched
        assert main.whatsapp_link_store.get_active_link_by_phone(active_phone)["user_id"] == uid_active
    finally:
        _cleanup_all(uid=uid_active, email=active_email, phone=active_phone)
        _cleanup_all(uid=uid_del, email=del_email, phone=del_phone)
        _cleanup_all(email=reused_email, phone=del_phone)


def test_concurrent_registration_with_same_whatsapp_number(client):
    race_phone = f"+9195{uuid.uuid4().int % 10**8:08d}"
    prefix = f"waconc_{uuid.uuid4().hex[:6]}"
    try:
        def _init(i: int) -> int:
            return client.post(
                "/api/auth/register/initiate",
                json={
                    "fullName": f"User {i}",
                    "companyName": "Conc Org",
                    "email": f"{prefix}_{i}@example.com",
                    "phoneNumber": race_phone,
                    "password": "ValidPass@2026",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(_init, [1, 2]))
        assert sorted(codes) == [200, 409]
    finally:
        _cleanup_all(email=f"{prefix}_1@example.com", phone=race_phone)
        _cleanup_all(email=f"{prefix}_2@example.com", phone=race_phone)
