import uuid
import pytest
from fastapi.testclient import TestClient

import main as main_module
from security import create_access_token, hash_password


def _make_user(role: str, user_type: str):
    uid = f"usr-rbac-{uuid.uuid4().hex[:8]}"
    user = {
        "id": uid,
        "fullName": f"RBAC {role}",
        "email": f"{uid}@example.test",
        "passwordHash": hash_password("StrongPass@2026!"),
        "phone": "+919876543210",
        "userType": user_type,
        "role": role,
        "organisation": f"Org {uid}",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    main_module.users_db[uid] = user
    token, sid = create_access_token(uid)
    main_module.sessions_db[sid] = uid
    return uid, sid, {"Authorization": f"Bearer {token}"}


def test_super_admin_full_console_and_role_hierarchy():
    sup_id, _, sup_h = _make_user("super_admin", "Admin")  # even if legacy userType was "Admin"
    adm_id, _, adm_h = _make_user("admin", "Admin")
    mfg_id, _, mfg_h = _make_user("manufacturer", "Manufacturer")
    target_id, target_sid, target_h = _make_user("manufacturer", "Manufacturer")

    try:
        with TestClient(main_module.app) as client:
            # 1. Super Admin profile returns normalized Super Administrator label
            me = client.get("/api/auth/me", headers=sup_h)
            assert me.status_code == 200
            assert me.json()["role"] == "super_admin"
            assert me.json()["userType"] == "Super Administrator"

            # 2. Super Admin can access all authorised platform-level admin modules
            for path in (
                "/api/admin/overview",
                "/api/admin/dashboard",
                "/api/admin/users",
                "/api/admin/reviewers",
                "/api/admin/roles",
                "/api/admin/regulatory/sources",
                "/api/admin/audit/business",
                "/api/admin/audit/security",
                "/api/admin/audit/integrity",
                "/api/admin/security/alerts",
                "/api/admin/system/health",
            ):
                r = client.get(path, headers=sup_h)
                assert r.status_code == 200, f"{path} failed: {r.status_code} {r.text}"

            # 3. Ordinary user cannot access Admin Console APIs (403)
            for path in ("/api/admin/overview", "/api/admin/dashboard", "/api/admin/audit/business", "/api/admin/audit/security", "/api/admin/roles"):
                r = client.get(path, headers=mfg_h)
                assert r.status_code == 403, f"Manufacturer accessed {path}"

            # 4. Ordinary Admin cannot promote self or others to super_admin, nor demote a super_admin
            self_esc = client.post(
                f"/api/admin/roles/assign?user_id={adm_id}",
                headers=adm_h,
                json={"role": "super_admin", "reason": "Self escalation test", "confirmed": True},
            )
            assert self_esc.status_code == 400

            prom_sup = client.post(
                f"/api/admin/roles/assign?user_id={mfg_id}",
                headers=adm_h,
                json={"role": "super_admin", "reason": "Unauthorized promotion", "confirmed": True},
            )
            assert prom_sup.status_code == 403

            demote_sup = client.post(
                f"/api/admin/roles/assign?user_id={sup_id}",
                headers=adm_h,
                json={"role": "manufacturer", "reason": "Unauthorized demotion", "confirmed": True},
            )
            assert demote_sup.status_code == 403

            # 5. Super Admin promotes target to admin -> old session is revoked, new login gets admin
            ok_prom = client.post(
                f"/api/admin/roles/assign?user_id={target_id}",
                headers=sup_h,
                json={"role": "admin", "reason": "Promoted for org admin verification", "confirmed": True},
            )
            assert ok_prom.status_code == 200
            assert main_module.sessions_db.get(target_sid) is None

            # Stale JWT from before role change must fail
            stale = client.get("/api/admin/dashboard", headers=target_h)
            assert stale.status_code == 401

            # New token reflects updated role
            new_tok, new_sid = create_access_token(target_id)
            main_module.sessions_db[new_sid] = target_id
            refreshed = client.get("/api/admin/dashboard", headers={"Authorization": f"Bearer {new_tok}"})
            assert refreshed.status_code == 200
    finally:
        for uid in (sup_id, adm_id, mfg_id, target_id):
            main_module.users_db.pop(uid, None)
            for k in [sk for sk, sv in main_module.sessions_db.items() if sv == uid]:
                main_module.sessions_db.pop(k, None)
