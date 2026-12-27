import io
import uuid
import pytest
from fastapi.testclient import TestClient

import main as main_module
from security import create_access_token, hash_password


def _make_user(role: str, user_type: str):
    uid = f"usr-revwf-{uuid.uuid4().hex[:8]}"
    user = {
        "id": uid,
        "fullName": f"WF {role}",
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
    tok, sid = create_access_token(uid)
    main_module.sessions_db[sid] = uid
    return uid, {"Authorization": f"Bearer {tok}"}


def test_complete_reviewer_document_review_workflow():
    adm_id, adm_h = _make_user("admin", "Admin")
    mfg_id, mfg_h = _make_user("manufacturer", "Manufacturer")
    rev1_id, rev1_h = _make_user("reviewer", "Reviewer")
    rev2_id, rev2_h = _make_user("reviewer", "Reviewer")

    app_id = None
    doc1_id = None
    doc2_id = None
    asg1_id = None
    asg2_id = None
    try:
        with TestClient(main_module.app) as client:
            # 1. Manufacturer creates application and uploads 2 documents
            r_app = client.post(
                "/api/applications",
                headers=mfg_h,
                json={
                    "productName": "Reviewer Workflow LED Bulb",
                    "productCategory": "Electronics & Lighting",
                    "manufacturer": "Test Mfg Pvt Ltd",
                    "countryOfOrigin": "India",
                    "description": "LED lamp for reviewer workflow test.",
                },
            )
            assert r_app.status_code == 200
            app_id = r_app.json()["id"]

            r_reqs = client.get(f"/api/applications/{app_id}/requirements", headers=mfg_h)
            assert r_reqs.status_code == 200
            reqs = r_reqs.json()
            req1_id = reqs[0]["id"] if reqs else None

            pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
            up1 = client.post(
                "/api/documents/upload",
                headers=mfg_h,
                data={"applicationId": app_id, "category": "Product Technical Data Sheet", "requirementId": req1_id or ""},
                files={"file": ("tech_sheet_v1.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
            )
            assert up1.status_code == 200, up1.text
            doc1_id = up1.json()["id"]

            # 2. Manufacturer cannot access reviewer queue or submit review decisions (403)
            assert client.get("/api/reviewer/applications", headers=mfg_h).status_code == 403
            assert client.post(
                f"/api/reviewer/documents/{doc1_id}/review",
                headers=mfg_h,
                json={"decision": "accept"},
            ).status_code == 403

            # 3. Admin assigns application to Reviewer 1
            asg_res = client.post(
                "/api/admin/assignments",
                headers=adm_h,
                json={"reviewerId": rev1_id, "applicationId": app_id, "note": "Initial review"},
            )
            assert asg_res.status_code == 200
            asg1_id = asg_res.json()["id"]

            # 4. Reviewer 1 sees it in My Review Queue; Reviewer 2 does NOT
            q1 = client.get("/api/reviewer/applications", headers=rev1_h)
            assert q1.status_code == 200
            assert any(item["applicationId"] == app_id for item in q1.json()["applications"])

            q2 = client.get("/api/reviewer/applications", headers=rev2_h)
            assert q2.status_code == 200
            assert not any(item["applicationId"] == app_id for item in q2.json()["applications"])

            # 5. Reviewer 2 (unassigned) cannot open application, download document, or review
            assert client.get(f"/api/reviewer/applications/{app_id}", headers=rev2_h).status_code == 403
            assert client.get(f"/api/documents/{doc1_id}/download", headers=rev2_h).status_code == 403
            assert client.post(
                f"/api/reviewer/documents/{doc1_id}/review",
                headers=rev2_h,
                json={"decision": "accept"},
            ).status_code == 403

            # 6. Reviewer 1 opens application, lists & previews/downloads document
            det1 = client.get(f"/api/reviewer/applications/{app_id}", headers=rev1_h)
            assert det1.status_code == 200
            assert any(d["id"] == doc1_id for d in det1.json()["documents"])

            dl1 = client.get(f"/api/documents/{doc1_id}/download?inline=true", headers=rev1_h)
            assert dl1.status_code == 200
            assert dl1.content.startswith(b"%PDF")

            # 7. Reject / request_correction requires remarks (>= 5 chars)
            bad_rej = client.post(
                f"/api/reviewer/documents/{doc1_id}/review",
                headers=rev1_h,
                json={"decision": "reject", "remarks": "no"},
            )
            assert bad_rej.status_code == 422

            # 8. Reviewer 1 requests correction -> Manufacturer sees activity & status
            corr_res = client.post(
                f"/api/reviewer/documents/{doc1_id}/review",
                headers=rev1_h,
                json={"decision": "request_correction", "remarks": "Please include rated wattage and BIS clause table."},
            )
            assert corr_res.status_code == 200
            assert corr_res.json()["document"]["status"] == "Resubmission Required"
            assert len(corr_res.json()["document"]["reviewHistory"]) == 1

            acts = client.get(f"/api/applications/{app_id}/activity", headers=mfg_h)
            assert acts.status_code == 200
            assert any("Correction Requested" in a.get("title", "") for a in acts.json())

            # 9. Manufacturer resubmits a corrected document -> Reviewer sees new version
            pdf_v2 = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n%%EOF\n"
            up2 = client.post(
                "/api/documents/upload",
                headers=mfg_h,
                data={
                    "applicationId": app_id,
                    "category": "Product Technical Data Sheet",
                    "requirementId": req1_id or "",
                    "replaceDocumentId": doc1_id,
                },
                files={"file": ("tech_sheet_v2.pdf", io.BytesIO(pdf_v2), "application/pdf")},
            )
            assert up2.status_code == 200
            doc2_id = up2.json()["id"]

            # 10. Admin reassigns to Reviewer 2 -> historical decisions on doc1 are preserved, Reviewer 2 can accept doc2
            reasg = client.patch(
                f"/api/admin/assignments/{asg1_id}",
                headers=adm_h,
                json={"reviewerId": rev2_id, "note": "Workload rebalance"},
            )
            assert reasg.status_code == 200
            asg2_id = reasg.json()["id"]

            det2 = client.get(f"/api/reviewer/applications/{app_id}", headers=rev2_h)
            assert det2.status_code == 200
            docs_after = {d["id"]: d for d in det2.json()["documents"]}
            assert docs_after[doc1_id]["status"] == "Replaced"
            assert len(docs_after[doc1_id]["reviewHistory"]) == 1  # preserved!
            assert doc2_id in docs_after

            acc_res = client.post(
                f"/api/reviewer/documents/{doc2_id}/review",
                headers=rev2_h,
                json={"decision": "accept", "remarks": "Verified wattage and BIS clause table."},
            )
            assert acc_res.status_code == 200
            assert acc_res.json()["document"]["status"] == "Verified"
            # Mandatory requirements still pending -> applicationReviewSummary must NOT be Review Completed
            if len(reqs) > 1:
                assert acc_res.json()["applicationReviewSummary"]["reviewStatus"] != "Review Completed"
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
