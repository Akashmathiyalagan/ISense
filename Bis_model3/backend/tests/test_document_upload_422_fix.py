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


def test_document_upload_scenarios(client):
    u1, h1 = _create_user_and_token("Manufacturer")
    u2, h2 = _create_user_and_token("Manufacturer")
    app_id = None
    try:
        app_res = client.post(
            "/api/applications",
            headers=h1,
            json={
                "productName": "Upload QA Lamp",
                "productCategory": "Lighting",
                "manufacturer": "QA Org",
                "countryOfOrigin": "India",
                "description": "QA lamp",
            },
        )
        assert app_res.status_code == 200
        app_id = app_res.json()["id"]
        reqs = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
        req_id = reqs[0]["id"]

        # 1. Valid Product Specification PDF
        r_spec = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": req_id},
            files={"file": ("product_spec.pdf", io.BytesIO(_pdf_bytes("Product Spec")), "application/pdf")},
        )
        assert r_spec.status_code == 200
        doc1_id = r_spec.json()["id"]
        assert r_spec.json()["classificationWarning"] is None

        # 2. Duplicate PDF -> 409
        r_dup = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": req_id},
            files={"file": ("product_spec.pdf", io.BytesIO(_pdf_bytes("Product Spec")), "application/pdf")},
        )
        assert r_dup.status_code == 409

        # 3. Valid Test Report & Manufacturer Certificate PDFs
        r_tr = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Test Report"},
            files={"file": ("test_report.pdf", io.BytesIO(_pdf_bytes("Test Report")), "application/pdf")},
        )
        assert r_tr.status_code == 200

        r_mc = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Manufacturer Certificate"},
            files={"file": ("factory_license.pdf", io.BytesIO(_pdf_bytes("Factory License")), "application/pdf")},
        )
        assert r_mc.status_code == 200

        # 4. Empty & Invalid PDFs -> 400
        r_empty = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("empty.pdf", io.BytesIO(b""), "application/pdf")},
        )
        assert r_empty.status_code == 400

        r_bad = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("fake.pdf", io.BytesIO(b"NOT_A_PDF"), "application/pdf")},
        )
        assert r_bad.status_code == 400

        # 5. Missing/non-existent requirementId -> 404
        r_req = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": "req-nonexistent"},
            files={"file": ("spec2.pdf", io.BytesIO(_pdf_bytes("Spec 2")), "application/pdf")},
        )
        assert r_req.status_code == 404

        # 6. Cross-user upload -> 403
        r_cross = client.post(
            "/api/documents/upload",
            headers=h2,
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("cross.pdf", io.BytesIO(_pdf_bytes("Cross")), "application/pdf")},
        )
        assert r_cross.status_code == 403

        # 7. Replacement + suitability warning on resume filename
        r_rep = client.post(
            "/api/documents/upload",
            headers=h1,
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": req_id, "replaceDocumentId": doc1_id},
            files={"file": ("Akash_Lenskart_resume.pdf", io.BytesIO(_pdf_bytes("Resume")), "application/pdf")},
        )
        assert r_rep.status_code == 200
        assert r_rep.json()["classificationWarning"] is not None
    finally:
        if app_id:
            main.documents_db[:] = [d for d in main.documents_db if d.get("applicationId") != app_id]
            main.applications_db[:] = [a for a in main.applications_db if a.get("id") != app_id]
            main.requirements_db.pop(app_id, None)
        main.users_db.pop(u1, None)
        main.users_db.pop(u2, None)
