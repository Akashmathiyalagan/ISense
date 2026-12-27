import io
import uuid
import pytest
from fastapi.testclient import TestClient

import main as main_module
from db.database import get_db
from db.repository import PostgresRepository
from security import create_access_token, hash_password


def _make_user(role: str, user_type: str):
    uid = f"usr-notif-{uuid.uuid4().hex[:8]}"
    user = {
        "id": uid,
        "fullName": f"Notif {role}",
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
    main_module.save_state_strict()
    tok, sid = create_access_token(uid)
    main_module.sessions_db[sid] = uid
    return uid, {"Authorization": f"Bearer {tok}"}


def test_complete_workflow_notifications_lifecycle_and_isolation():
    adm_id, adm_h = _make_user("admin", "Admin")
    mfg_id, mfg_h = _make_user("manufacturer", "Manufacturer")
    rev1_id, rev1_h = _make_user("reviewer", "Reviewer")
    rev2_id, rev2_h = _make_user("reviewer", "Reviewer")

    app_id = None
    asg1_id = None
    asg2_id = None
    try:
        with TestClient(main_module.app) as client:
            r_app = client.post(
                "/api/applications",
                headers=mfg_h,
                json={
                    "productName": "Notif Test LED",
                    "productCategory": "Electronics & Lighting",
                    "manufacturer": "Notif Mfg",
                    "countryOfOrigin": "India",
                    "description": "Notification lifecycle test.",
                },
            )
            assert r_app.status_code == 200
            app_id = r_app.json()["id"]

            r_reqs = client.get(f"/api/applications/{app_id}/requirements", headers=mfg_h)
            reqs = r_reqs.json()
            req1_id = reqs[0]["id"] if reqs else ""

            pdf_v1 = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
            up1 = client.post(
                "/api/documents/upload",
                headers=mfg_h,
                data={"applicationId": app_id, "category": "Product Technical Data Sheet", "requirementId": req1_id},
                files={"file": ("notif_v1.pdf", io.BytesIO(pdf_v1), "application/pdf")},
            )
            assert up1.status_code == 200
            doc1_id = up1.json()["id"]

            # 1. Admin assigns application -> Reviewer 1 receives notification
            asg1 = client.post(
                "/api/admin/assignments",
                headers=adm_h,
                json={"reviewerId": rev1_id, "applicationId": app_id, "note": "Please review"},
            )
            assert asg1.status_code == 200
            asg1_id = asg1.json()["id"]

            r1_notifs = client.get("/api/notifications", headers=rev1_h)
            assert r1_notifs.status_code == 200
            assert r1_notifs.json()["unreadCount"] >= 1
            asg_notif = next(n for n in r1_notifs.json()["notifications"] if n["eventType"] == "application_assigned")
            assert asg_notif["linkUrl"] == f"/reviewer/applications/{app_id}"

            # 2. Cross-user notification access denial (Manufacturer/Reviewer2 cannot mark Reviewer1's notification read)
            assert client.post(f"/api/notifications/{asg_notif['id']}/read", headers=mfg_h).status_code == 403
            assert client.post(f"/api/notifications/{asg_notif['id']}/read", headers=rev2_h).status_code == 403

            # 3. Reviewer 1 marks notification read & opens application -> Manufacturer gets review_started notification
            mk = client.post(f"/api/notifications/{asg_notif['id']}/read", headers=rev1_h)
            assert mk.status_code == 200
            assert mk.json()["isRead"] is True

            assert client.get(f"/api/reviewer/applications/{app_id}", headers=rev1_h).status_code == 200
            # Opening again must NOT duplicate review_started notification (idempotency)
            assert client.get(f"/api/reviewer/applications/{app_id}", headers=rev1_h).status_code == 200

            mfg_n1 = client.get("/api/notifications", headers=mfg_h).json()
            start_notifs = [n for n in mfg_n1["notifications"] if n["eventType"] == "application_review_started"]
            assert len(start_notifs) == 1
            assert start_notifs[0]["linkUrl"] == f"/applications/{app_id}"

            # 4. Reviewer 1 requests correction -> Manufacturer receives correction notification with remarks
            corr = client.post(
                f"/api/reviewer/documents/{doc1_id}/review",
                headers=rev1_h,
                json={"decision": "request_correction", "remarks": "Missing rated voltage table."},
            )
            assert corr.status_code == 200
            mfg_n2 = client.get("/api/notifications", headers=mfg_h).json()
            corr_notifs = [n for n in mfg_n2["notifications"] if n["eventType"] == "document_correction_requested"]
            assert len(corr_notifs) == 1
            assert "Missing rated voltage table" in corr_notifs[0]["message"]

            # 5. Manufacturer resubmits -> Reviewer 1 receives resubmission notification
            pdf_v2 = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n%%EOF\n"
            up2 = client.post(
                "/api/documents/upload",
                headers=mfg_h,
                data={
                    "applicationId": app_id,
                    "category": "Product Technical Data Sheet",
                    "requirementId": req1_id,
                    "replaceDocumentId": doc1_id,
                },
                files={"file": ("notif_v2.pdf", io.BytesIO(pdf_v2), "application/pdf")},
            )
            assert up2.status_code == 200
            doc2_id = up2.json()["id"]

            r1_n2 = client.get("/api/notifications", headers=rev1_h).json()
            assert any(n["eventType"] == "document_resubmitted" for n in r1_n2["notifications"])

            # 6. Admin reassigns -> Reviewer 2 gets assigned, Reviewer 1 gets removed
            reasg = client.patch(
                f"/api/admin/assignments/{asg1_id}",
                headers=adm_h,
                json={"reviewerId": rev2_id, "note": "Reassign"},
            )
            assert reasg.status_code == 200
            asg2_id = reasg.json()["id"]

            assert any(n["eventType"] == "application_reassigned_to_you" for n in client.get("/api/notifications", headers=rev2_h).json()["notifications"])
            assert any(n["eventType"] == "application_removed_from_queue" for n in client.get("/api/notifications", headers=rev1_h).json()["notifications"])

            # 7. Reviewer 2 accepts doc2 -> Manufacturer receives acceptance notification
            acc = client.post(
                f"/api/reviewer/documents/{doc2_id}/review",
                headers=rev2_h,
                json={"decision": "accept", "remarks": "Approved after voltage table update."},
            )
            assert acc.status_code == 200
            mfg_n3 = client.get("/api/notifications", headers=mfg_h).json()
            assert any(n["eventType"] == "document_accepted" for n in mfg_n3["notifications"])

            # 8. Idempotency check on direct helper
            with get_db() as s:
                _, created1 = PostgresRepository.create_user_notification_tx(
                    s,
                    recipient_user_id=mfg_id,
                    event_type="document_accepted",
                    title="Dup",
                    message="Dup",
                    link_url="/dashboard",
                    idempotency_key=f"idem-dup-{app_id}",
                )
                _, created2 = PostgresRepository.create_user_notification_tx(
                    s,
                    recipient_user_id=mfg_id,
                    event_type="document_accepted",
                    title="Dup",
                    message="Dup",
                    link_url="/dashboard",
                    idempotency_key=f"idem-dup-{app_id}",
                )
                assert created1 is True
                assert created2 is False
    finally:
        if app_id:
            main_module.applications_db[:] = [a for a in main_module.applications_db if a.get("id") != app_id]
            main_module.requirements_db.pop(app_id, None)
            main_module.documents_db[:] = [d for d in main_module.documents_db if d.get("applicationId") != app_id]
            main_module.activities_db[:] = [a for a in main_module.activities_db if a.get("applicationId") != app_id]
        for aid in (asg1_id, asg2_id):
            if aid:
                main_module.reviewer_assignments_db[:] = [a for a in main_module.reviewer_assignments_db if a.get("id") != aid]
        for uid in (adm_id, mfg_id, rev1_id, rev2_id):
            main_module.users_db.pop(uid, None)
            for k in [sk for sk, sv in main_module.sessions_db.items() if sv == uid]:
                main_module.sessions_db.pop(k, None)
        main_module.save_state_strict()


def test_notification_rollback_unauthenticated_and_mark_all_read(monkeypatch):
    adm_id, adm_h = _make_user("admin", "Admin")
    mfg_id, mfg_h = _make_user("manufacturer", "Manufacturer")
    rev_id, rev_h = _make_user("reviewer", "Reviewer")

    app_id = None
    try:
        with TestClient(main_module.app) as client:
            # Unauthenticated / invalid token rejected with 401
            assert client.get("/api/notifications").status_code == 401
            assert client.post("/api/notifications/nonexistent/read").status_code == 401

            r_app = client.post(
                "/api/applications",
                headers=mfg_h,
                json={
                    "productName": "Rollback Notif Lamp",
                    "productCategory": "Electronics & Lighting",
                    "manufacturer": "Rollback Mfg",
                    "countryOfOrigin": "India",
                    "description": "Rollback test",
                },
            )
            assert r_app.status_code == 200
            app_id = r_app.json()["id"]

            # Simulate persistence failure during assignment -> must return 503 and create NO notification
            def _boom():
                raise RuntimeError("Simulated DB failure")

            monkeypatch.setattr(main_module, "save_state_strict", _boom)
            fail_asg = client.post(
                "/api/admin/assignments",
                headers=adm_h,
                json={"reviewerId": rev_id, "applicationId": app_id},
            )
            assert fail_asg.status_code == 503
            monkeypatch.undo()

            rev_n = client.get("/api/notifications", headers=rev_h).json()
            assert not any(n.get("applicationId") == app_id for n in rev_n["notifications"])

            # Successful assignment creates notification, and mark-all-read clears unreadCount
            ok_asg = client.post(
                "/api/admin/assignments",
                headers=adm_h,
                json={"reviewerId": rev_id, "applicationId": app_id},
            )
            assert ok_asg.status_code == 200
            assert client.get("/api/notifications", headers=rev_h).json()["unreadCount"] >= 1
            mr = client.post("/api/notifications/read-all", headers=rev_h)
            assert mr.status_code == 200
            assert client.get("/api/notifications", headers=rev_h).json()["unreadCount"] == 0
    finally:
        if app_id:
            main_module.applications_db[:] = [a for a in main_module.applications_db if a.get("id") != app_id]
            main_module.requirements_db.pop(app_id, None)
            main_module.reviewer_assignments_db[:] = [a for a in main_module.reviewer_assignments_db if a.get("applicationId") != app_id]
        for uid in (adm_id, mfg_id, rev_id):
            main_module.users_db.pop(uid, None)
            for k in [sk for sk, sv in main_module.sessions_db.items() if sv == uid]:
                main_module.sessions_db.pop(k, None)
        main_module.save_state_strict()
