import os
import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main
from admin_operations import ROLE_PERMISSIONS, has_permission
from commands.bootstrap_super_admin import BootstrapError, bootstrap_super_admin
from db.database import get_database_url, get_db


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_pg_user(
    *,
    email: str,
    role: str = "manufacturer",
    email_verified: bool = True,
    account_status: str = "active",
):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    norm_email = email.strip().lower()
    with main.state_lock:
        main.users_db[uid] = {
            "id": uid,
            "fullName": "Bootstrap QA User",
            "email": norm_email,
            "passwordHash": main.hash_password("ValidPass@2026"),
            "phone": "+919876543210",
            "userType": "Super Administrator" if role == "super_admin" else "Manufacturer",
            "role": role,
            "organisation": "Bootstrap QA Org",
            "emailVerified": email_verified,
            "whatsappVerified": True,
            "accountStatus": account_status,
        }
        tok, jti = main.create_access_token(uid)
        main.sessions_db[jti] = uid
        main.save_state_strict()
    return uid, norm_email, tok


def _cleanup_pg_user(uid: str):
    with main.state_lock:
        main.users_db.pop(uid, None)
        for jti in [k for k, v in main.sessions_db.items() if v == uid]:
            main.sessions_db.pop(jti, None)
    if get_database_url():
        with get_db() as s:
            s.execute(text("DELETE FROM organisation_memberships WHERE user_id = :u"), {"u": uid})
            s.execute(text("DELETE FROM user_sessions WHERE user_id = :u"), {"u": uid})
            s.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})


def test_bootstrap_super_admin_lifecycle_and_security(client):
    if not get_database_url():
        pytest.skip("PostgreSQL required")

    uid_m, em_m, tok_m = _create_pg_user(email=f"bootm_{uuid.uuid4().hex[:8]}@example.com", role="manufacturer")
    uid_unv, em_unv, _ = _create_pg_user(
        email=f"bootunv_{uuid.uuid4().hex[:8]}@example.com",
        role="manufacturer",
        email_verified=False,
    )
    uid_other, em_other, tok_other = _create_pg_user(
        email=f"bootnorm_{uuid.uuid4().hex[:8]}@example.com",
        role="manufacturer",
    )

    # Temporarily demote any pre-existing super_admin rows in isolated pytest DB during test, restore in finally
    saved_super_ids: list[str] = []
    try:
        with get_db() as s:
            saved_super_ids = list(
                s.execute(
                    text("SELECT id FROM users WHERE role = 'super_admin' AND account_status = 'active'")
                ).scalars().all()
            )
            if saved_super_ids:
                s.execute(
                    text("UPDATE users SET role = 'admin' WHERE id = ANY(:ids)"),
                    {"ids": saved_super_ids},
                )

        # 1. Normal manufacturer cannot access admin endpoints
        assert client.get("/api/admin/roles", headers={"Authorization": f"Bearer {tok_other}"}).status_code == 403

        # 2. Reject production environment
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            with pytest.raises(BootstrapError, match="local development"):
                bootstrap_super_admin(email=em_m, auto_confirm=True)

        # 3. Reject unknown email
        with pytest.raises(BootstrapError, match="no registered user"):
            bootstrap_super_admin(email=f"missing_{uuid.uuid4().hex[:6]}@example.com", auto_confirm=True)

        # 4. Reject unverified account
        with pytest.raises(BootstrapError, match="email verification"):
            bootstrap_super_admin(email=em_unv, auto_confirm=True)

        # 5. Require explicit confirmation when auto_confirm=False and callback declines
        with pytest.raises(BootstrapError, match="cancelled"):
            bootstrap_super_admin(email=em_m, confirm_callback=lambda _: False, auto_confirm=False)

        # 6. Succeed when no active super_admin exists and confirmed
        res = bootstrap_super_admin(email=em_m, auto_confirm=True)
        assert res["status"] == "promoted"
        assert res["role"] == "super_admin"
        assert res["userType"] == "Super Administrator"

        # 7. Reject duplicate / second bootstrap once super_admin exists
        with pytest.raises(BootstrapError, match="already exists"):
            bootstrap_super_admin(email=em_other, auto_confirm=True)

        # 8. Verify DB role, security audit event, and RLS still enabled
        with get_db() as s:
            row = s.execute(text("SELECT role, user_type FROM users WHERE id = :u"), {"u": uid_m}).fetchone()
            assert row == ("super_admin", "Super Administrator")

            ev = s.execute(
                text(
                    "SELECT event_type, actor_id, target_id FROM security_events "
                    "WHERE target_id = :u AND event_type = 'admin_role_changed' ORDER BY seq DESC LIMIT 1"
                ),
                {"u": uid_m},
            ).fetchone()
            assert ev is not None
            assert ev[0] == "admin_role_changed"
            assert ev[1] == "system:bootstrap_super_admin"

            rls_rows = s.execute(
                text(
                    "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE relname IN ('users', 'security_events')"
                )
            ).fetchall()
            assert all(bool(r[1]) and bool(r[2]) for r in rls_rows)

        # 9. Verify effective permissions & admin endpoint access after promotion
        main.users_db[uid_m]["role"] = "super_admin"
        main.users_db[uid_m]["userType"] = "Super Administrator"
        assert has_permission(main.users_db[uid_m], "manage_roles")
        assert ROLE_PERMISSIONS["super_admin"] >= {"manage_roles", "manage_security_alerts", "manage_regulatory_sources"}
        assert client.get("/api/admin/roles", headers={"Authorization": f"Bearer {tok_m}"}).status_code == 200
        # Unrelated user remains manufacturer
        assert main.users_db[uid_other]["role"] == "manufacturer"
    finally:
        with get_db() as s:
            if saved_super_ids:
                s.execute(
                    text("UPDATE users SET role = 'super_admin' WHERE id = ANY(:ids)"),
                    {"ids": saved_super_ids},
                )
        _cleanup_pg_user(uid_m)
        _cleanup_pg_user(uid_unv)
        _cleanup_pg_user(uid_other)
