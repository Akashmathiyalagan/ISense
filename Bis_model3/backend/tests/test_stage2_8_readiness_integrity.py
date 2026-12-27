import io
import uuid
import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def client():
    return TestClient(main.app)


def _create_user_and_token(role: str = "Manufacturer"):
    uid = f"user_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    main.users_db[uid] = {
        "id": uid,
        "fullName": f"Test {role}",
        "email": email,
        "passwordHash": main.hash_password("TestPass!234"),
        "phone": "+919876543210",
        "userType": role,
        "role": role.lower(),
        "organisation": "QA Org",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    token, jti = main.create_access_token(uid)
    main.sessions_db[jti] = uid
    return uid, {"Authorization": f"Bearer {token}"}


def _pdf_bytes(label: str) -> bytes:
    return (
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >> endobj\n"
        + f"4 0 obj << /Length {len(label) + 30} >> stream\nBT /F1 12 Tf 72 720 Td ({label}) Tj ET\nendstream endobj\n".encode("ascii")
        + b"xref\n0 5\n0000000000 65535 f \ntrailer << /Size 5 /Root 1 0 R >>\nstartxref\n200\n%%EOF\n"
    )


def test_self_verification_blocked_and_readiness_count_integrity(client):
    owner_admin_id, owner_hdrs = _create_user_and_token("Admin")
    indep_rev_id, rev_hdrs = _create_user_and_token("Reviewer")
    app_id = None
    try:
        app_res = client.post(
            "/api/applications",
            headers=owner_hdrs,
            json={
                "productName": "Stage28 Keyboard",
                "productCategory": "Electronics",
                "manufacturer": "QA Org",
                "countryOfOrigin": "India",
                "description": "Stage 2.8 integrity test",
            },
        )
        assert app_res.status_code == 200
        app_id = app_res.json()["id"]
        reqs = client.get(f"/api/applications/{app_id}/requirements", headers=owner_hdrs).json()
        assert len(reqs) >= 2

        # Upload 1 valid doc mapped to req 0, plus 1 flagged resume mapped to req 1, plus 1 unmapped doc
        d1 = client.post(
            "/api/documents/upload",
            headers=owner_hdrs,
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": reqs[0]["id"]},
            files={"file": ("spec.pdf", io.BytesIO(_pdf_bytes("Spec")), "application/pdf")},
        ).json()
        d2 = client.post(
            "/api/documents/upload",
            headers=owner_hdrs,
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": reqs[1]["id"]},
            files={"file": ("Akash_M_Resume_AMInfoweb.pdf", io.BytesIO(_pdf_bytes("Resume")), "application/pdf")},
        ).json()
        d_extra = client.post(
            "/api/documents/upload",
            headers=owner_hdrs,
            data={"applicationId": app_id, "category": "Marking & Artwork"},
            files={"file": ("extra.pdf", io.BytesIO(_pdf_bytes("Extra")), "application/pdf")},
        ).json()

        # Owner (even with Admin role!) cannot verify their own documents -> 403
        assert client.patch(f"/api/documents/{d1['id']}", headers=owner_hdrs, json={"status": "Verified"}).status_code == 403

        # Independent reviewer verifies d1 and d_extra
        assert client.patch(f"/api/documents/{d1['id']}", headers=rev_hdrs, json={"status": "Verified"}).status_code == 200
        assert client.patch(f"/api/documents/{d_extra['id']}", headers=rev_hdrs, json={"status": "Verified"}).status_code == 200

        # Flagged resume doc cannot be verified without >=10 char justification note -> 400
        assert client.patch(f"/api/documents/{d2['id']}", headers=rev_hdrs, json={"status": "Verified"}).status_code == 400
        # Reviewer rejects flagged resume -> readiness cannot be 100% and completedDocuments <= totalDocuments
        assert client.patch(f"/api/documents/{d2['id']}", headers=rev_hdrs, json={"status": "Rejected", "note": "Personal resume is not valid product spec"}).status_code == 200

        app_after = client.get(f"/api/applications/{app_id}", headers=owner_hdrs).json()
        assert app_after["completedDocuments"] <= app_after["totalDocuments"]
        assert app_after["completedDocuments"] == 1
        assert app_after["readinessScore"] < 100
        assert app_after["status"] == "In Progress"
    finally:
        if app_id:
            main.documents_db[:] = [d for d in main.documents_db if d.get("applicationId") != app_id]
            main.applications_db[:] = [a for a in main.applications_db if a.get("id") != app_id]
            main.requirements_db.pop(app_id, None)
        main.users_db.pop(owner_admin_id, None)
        main.users_db.pop(indep_rev_id, None)
