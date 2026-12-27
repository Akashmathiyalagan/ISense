import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main
from db.database import get_database_url, get_db


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user(
    *,
    email: str,
    password: str = "ValidPass@2026",
    account_status: str = "active",
    email_verified: bool = True,
    whatsapp_verified: bool = True,
    is_active: bool = True,
):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    norm_email = email.strip().lower()
    with main.state_lock:
        main.users_db[uid] = {
            "id": uid,
            "fullName": "Login QA User",
            "email": norm_email,
            "passwordHash": main.hash_password(password),
            "phone": "+919876543210",
            "userType": "Manufacturer",
            "role": "manufacturer",
            "organisation": "Login QA Org",
            "emailVerified": email_verified,
            "whatsappVerified": whatsapp_verified,
            "accountStatus": account_status,
            "isActive": is_active,
        }
        main.save_state_strict()
    return uid, norm_email


def _cleanup_user(uid: str, email: str | None = None):
    with main.state_lock:
        main.users_db.pop(uid, None)
        for jti in [k for k, v in main.sessions_db.items() if v == uid]:
            main.sessions_db.pop(jti, None)
    if email:
        main._failed_login_tracker.reset(f"fail:{email.strip().lower()}")
    if get_database_url():
        with get_db() as s:
            s.execute(text("DELETE FROM organisation_memberships WHERE user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM user_sessions WHERE user_id = :uid"), {"uid": uid})
            s.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})


def _cleanup_pending(email: str):
    norm = email.strip().lower()
    if get_database_url():
        with get_db() as s:
            s.execute(
                text("DELETE FROM pending_registrations WHERE email = :e"),
                {"e": norm},
            )


def test_login_unknown_vs_wrong_password_equivalence_and_no_session(client):
    unknown_email = f"never_{uuid.uuid4().hex[:8]}@example.com"
    uid, reg_email = _create_user(email=f"reg_{uuid.uuid4().hex[:8]}@example.com")
    sessions_before = dict(main.sessions_db)
    try:
        r_unknown = client.post("/api/auth/login", json={"email": unknown_email, "password": "SomePassword@1"})
        r_wrong = client.post("/api/auth/login", json={"email": reg_email, "password": "WrongPassword@1"})

        assert r_unknown.status_code == 401
        assert r_wrong.status_code == 401
        assert r_unknown.json() == r_wrong.json() == {"detail": "Invalid email or password."}
        assert "token" not in r_unknown.json()
        assert "token" not in r_wrong.json()
        assert dict(main.sessions_db) == sessions_before
    finally:
        main._failed_login_tracker.reset(f"fail:{unknown_email}")
        _cleanup_user(uid, reg_email)


def test_login_valid_credentials_case_and_whitespace_normalization(client):
    uid, reg_email = _create_user(email=f"norm_{uuid.uuid4().hex[:8]}@example.com")
    try:
        res = client.post(
            "/api/auth/login",
            json={"email": f"  {reg_email.upper()}  ", "password": "ValidPass@2026"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["token"]
        assert body["user"]["email"] == reg_email
    finally:
        _cleanup_user(uid, reg_email)


def test_login_unverified_deactivated_suspended_and_deleted_accounts(client):
    uid_unv, em_unv = _create_user(
        email=f"unv_{uuid.uuid4().hex[:8]}@example.com",
        account_status="pending_verification",
        email_verified=False,
    )
    uid_deact, em_deact = _create_user(
        email=f"deact_{uuid.uuid4().hex[:8]}@example.com",
        account_status="deactivated",
        is_active=False,
    )
    uid_del, em_del = _create_user(email=f"del_{uuid.uuid4().hex[:8]}@example.com")
    try:
        r_unv = client.post("/api/auth/login", json={"email": em_unv, "password": "ValidPass@2026"})
        assert r_unv.status_code == 403
        assert "verification" in r_unv.json()["detail"].lower()

        r_deact = client.post("/api/auth/login", json={"email": em_deact, "password": "ValidPass@2026"})
        assert r_deact.status_code == 403
        assert "deactivated" in r_deact.json()["detail"].lower()

        with patch.object(main.registration_store, "is_user_deleted", return_value=True):
            r_del = client.post("/api/auth/login", json={"email": em_del, "password": "ValidPass@2026"})
            assert r_del.status_code == 401
            assert r_del.json()["detail"] == "Invalid email or password."
    finally:
        _cleanup_user(uid_unv, em_unv)
        _cleanup_user(uid_deact, em_deact)
        _cleanup_user(uid_del, em_del)


def test_login_rate_limiting_and_db_unavailable(client):
    uid, reg_email = _create_user(email=f"rl_{uuid.uuid4().hex[:8]}@example.com")
    try:
        for _ in range(5):
            r = client.post("/api/auth/login", json={"email": reg_email, "password": "BadPassword@1"})
            assert r.status_code == 401
        r_locked = client.post("/api/auth/login", json={"email": reg_email, "password": "ValidPass@2026"})
        assert r_locked.status_code == 429
        assert "too many" in r_locked.json()["detail"].lower()
    finally:
        _cleanup_user(uid, reg_email)

    # DB unavailable -> 503 and no session created
    uid2, em2 = _create_user(email=f"dbdown_{uuid.uuid4().hex[:8]}@example.com")
    sessions_before = dict(main.sessions_db)
    try:
        with (
            patch.object(main, "get_database_url", return_value="postgresql+psycopg://invalid"),
            patch.object(main, "get_db", side_effect=RuntimeError("DB connection down")),
        ):
            r_503 = client.post("/api/auth/login", json={"email": em2, "password": "ValidPass@2026"})
            assert r_503.status_code == 503
            assert "unavailable" in r_503.json()["detail"].lower()
            assert dict(main.sessions_db) == sessions_before
    finally:
        _cleanup_user(uid2, em2)


def test_registration_new_duplicate_resume_unverified_and_concurrent(client):
    uid_existing, existing_email = _create_user(email=f"exist_{uuid.uuid4().hex[:8]}@example.com")
    new_email = f"newreg_{uuid.uuid4().hex[:8]}@example.com"
    phone_1 = f"+9198{uuid.uuid4().int % 10**8:08d}"
    phone_2 = f"+9197{uuid.uuid4().int % 10**8:08d}"
    race_email_prefix = f"race_{uuid.uuid4().hex[:6]}"
    race_phone = f"+9196{uuid.uuid4().int % 10**8:08d}"
    try:
        # 1. Duplicate verified email rejected with 409 + sign in / recovery guidance
        r_dup = client.post(
            "/api/auth/register/initiate",
            json={
                "fullName": "Existing User",
                "companyName": "Existing Co",
                "email": existing_email,
                "phoneNumber": phone_1,
                "password": "Password@2026",
            },
        )
        assert r_dup.status_code == 409
        assert "already exists" in r_dup.json()["detail"].lower()

        # 2. New email succeeds
        r_new = client.post(
            "/api/auth/register/initiate",
            json={
                "fullName": "New User",
                "companyName": "New Co",
                "email": new_email,
                "phoneNumber": phone_2,
                "password": "Password@2026",
            },
        )
        assert r_new.status_code == 200
        reg_id = r_new.json()["registrationId"]

        # 3. Unverified login with correct password returns 403 verification guidance
        r_unv_login = client.post(
            "/api/auth/login",
            json={"email": new_email, "password": "Password@2026"},
        )
        assert r_unv_login.status_code == 403
        assert "verification" in r_unv_login.json()["detail"].lower()

        # 4. Re-initiating unverified registration with matching password resumes existing session
        r_resume = client.post(
            "/api/auth/register/initiate",
            json={
                "fullName": "New User Updated",
                "companyName": "New Co",
                "email": new_email,
                "phoneNumber": phone_2,
                "password": "Password@2026",
            },
        )
        assert r_resume.status_code == 200
        assert r_resume.json()["registrationId"] == reg_id
        assert r_resume.json()["resumed"] is True

        # 5. Concurrent registration for same phone -> 1 succeeds (200), 1 rejected (409)
        def _do_race(idx: int) -> int:
            return client.post(
                "/api/auth/register/initiate",
                json={
                    "fullName": f"Race {idx}",
                    "companyName": "Race Co",
                    "email": f"{race_email_prefix}_{idx}@example.com",
                    "phoneNumber": race_phone,
                    "password": "Password@2026",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(_do_race, [1, 2]))
        assert sorted(codes) == [200, 409]
    finally:
        _cleanup_user(uid_existing, existing_email)
        _cleanup_pending(new_email)
        _cleanup_pending(f"{race_email_prefix}_1@example.com")
        _cleanup_pending(f"{race_email_prefix}_2@example.com")
