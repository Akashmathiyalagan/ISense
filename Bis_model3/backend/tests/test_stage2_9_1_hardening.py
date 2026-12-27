import io
import os
import time
import uuid
import tempfile
import pytest
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

import main
from document_intelligence import (
    DOCUMENT_TYPES,
    RULE_VERSION,
    classify_document,
    extract_document_content,
    extract_structured_fields,
    match_document_to_requirement,
    compute_validation_decision,
)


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


def _pdf_bytes(text: str) -> bytes:
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    lines = safe.split("\n")
    stream_cmds = ["BT", "/F1 11 Tf", "50 750 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            stream_cmds.append("0 -14 Td")
        stream_cmds.append(f"({line}) Tj")
    stream_cmds.append("ET")
    stream = "\n".join(stream_cmds).encode("latin-1", errors="replace")
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        + f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
        + stream
        + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n300\n%%EOF\n"
    )


def test_mandatory_missing_and_low_confidence_fields_cannot_pass():
    app = {
        "id": "APP-TEST",
        "productName": "Power Adapter",
        "manufacturer": "Acme Power Pvt Ltd",
        "modelNumber": "AP-65W",
        "standards": ["IS 13252 (Part 1)"],
    }
    req = {"id": "req-1", "title": "Laboratory Test Report"}
    # Missing mandatory reportNumber & testResults
    pages = [{
        "pageNumber": 1,
        "text": "LABORATORY TEST REPORT\nLaboratory Name: NABL Lab\nApplicant: Acme Power Pvt Ltd\nTest Standard: IS 13252 (Part 1)",
    }]
    cls = classify_document(pages[0]["text"], "report.pdf", "Test Report")
    fields = extract_structured_fields(cls["predictedType"], pages)
    match = match_document_to_requirement({"id": "doc-1", "category": "Test Report"}, app, req, cls, fields, pages[0]["text"])
    assert match["isMatch"] is False
    assert any("reportNumber" in m for m in match["mismatches"])

    dec = compute_validation_decision(
        {"extractionStatus": "SUCCESS", "extractionLimitations": [], "securityWarnings": []},
        cls,
        match,
        {"hasMaterialConflict": False, "findings": []},
        {"status": "REGISTRY_RECORD_MATCHED", "sources": [{"sourceId": "DOC-IS13252", "version": "1.0"}], "note": ""},
        {"authenticityStatus": "AUTHENTICITY_NOT_VERIFIED"},
    )
    assert dec["validationStatus"] == "ACTION_REQUIRED"
    assert dec["canSatisfyRequirement"] is False
    assert dec["ruleVersion"] == RULE_VERSION
    assert dec["requirementId"] == "req-1"
    assert dec["applicationId"] == "APP-TEST"
    assert dec["documentId"] == "doc-1"
    assert dec["decisionTimestamp"]
    assert dec["regulatorySourceRefs"] == [{"sourceId": "DOC-IS13252", "version": "1.0"}]

    # Low-confidence mandatory field also blocked
    fields["reportNumber"] = {"value": "R-1", "sourcePage": 1, "confidence": 0.30, "validationStatus": "EXTRACTED"}
    fields["testResults"] = {"value": "PASS", "sourcePage": 1, "confidence": 0.90, "validationStatus": "EXTRACTED"}
    match_low = match_document_to_requirement({"id": "doc-1", "category": "Test Report"}, app, req, cls, fields, pages[0]["text"])
    assert match_low["isMatch"] is False
    assert any("low extraction confidence" in m.lower() for m in match_low["mismatches"])


def test_correction_reanalysis_history_concurrency_and_e2e_workflow(client):
    owner_id, hdrs = _create_user_and_token("Manufacturer")
    other_id, other_hdrs = _create_user_and_token("Manufacturer")
    rev_id, rev_hdrs = _create_user_and_token("Reviewer")
    app_id = None
    try:
        res = client.post(
            "/api/applications",
            json={
                "productName": "Industrial Router",
                "productCategory": "Electronics & IT Equipment",
                "manufacturer": "NetCore India Pvt Ltd",
                "modelNumber": "NR-500",
                "countryOfOrigin": "India",
                "description": "Stage 2.9.1 E2E test",
                "standards": ["IS 13252 (Part 1)"],
            },
            headers=hdrs,
        )
        assert res.status_code == 200
        app_id = res.json()["id"]
        reqs = client.get(f"/api/applications/{app_id}/requirements", headers=hdrs).json()
        req_id = reqs[0]["id"]

        # Upload datasheet missing Model No initially -> ACTION_REQUIRED
        ds_pdf = _pdf_bytes(
            "PRODUCT TECHNICAL DATA SHEET\n"
            "Product Name: Industrial Router\n"
            "Manufacturer: NetCore India Pvt Ltd\n"
            "Electrical Ratings: 12V DC, 2A\n"
            "Referenced Standards: IS 13252 (Part 1)"
        )
        up = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": req_id},
            files={"file": ("router_ds.pdf", io.BytesIO(ds_pdf), "application/pdf")},
            headers=hdrs,
        )
        assert up.status_code == 200
        doc = up.json()
        assert doc["intelligence"]["validationVersion"] == 1
        assert doc["validationStatus"] == "ACTION_REQUIRED"

        # Unauthenticated & cross-user blocked
        assert client.post(f"/api/documents/{doc['id']}/analyze").status_code == 401
        assert client.post(f"/api/documents/{doc['id']}/analyze", headers=other_hdrs).status_code == 403
        assert client.patch(f"/api/documents/{doc['id']}/metadata", json={"corrections": {"modelNumber": "NR-500"}}, headers=other_hdrs).status_code == 403

        # Metadata correction preserves original extracted value, tags USER_CORRECTED, rematches, increments version
        corr = client.patch(
            f"/api/documents/{doc['id']}/metadata",
            json={"corrections": {"modelNumber": "NR-500"}, "note": "Added missing model from cover", "expectedVersion": 1},
            headers=hdrs,
        )
        assert corr.status_code == 200
        c_intel = corr.json()["intelligence"]
        assert c_intel["validationVersion"] == 2
        assert len(c_intel["validationHistory"]) == 1
        assert c_intel["extractedFields"]["modelNumber"]["value"] is None
        assert c_intel["userCorrectedFields"]["modelNumber"] == "NR-500"
        assert c_intel["requirementMatch"]["usedUserCorrectedValues"] is True
        assert any("USER_CORRECTED" in w for w in c_intel["decision"]["warnings"])

        # Optimistic concurrency conflict -> 409 on stale expectedVersion=1
        stale = client.post(f"/api/documents/{doc['id']}/analyze", json={"expectedVersion": 1}, headers=hdrs)
        assert stale.status_code == 409

        # Re-analysis with expectedVersion=2 -> version 3 + 2 history entries
        re_an = client.post(f"/api/documents/{doc['id']}/analyze", json={"expectedVersion": 2}, headers=hdrs)
        assert re_an.status_code == 200
        assert re_an.json()["intelligence"]["validationVersion"] == 3
        assert len(re_an.json()["intelligence"]["validationHistory"]) == 2

        # Reviewer verifies -> readiness updates
        ver = client.patch(f"/api/documents/{doc['id']}", json={"status": "Verified", "note": "Checked cover page."}, headers=rev_hdrs)
        assert ver.status_code == 200
        app_after = client.get(f"/api/applications/{app_id}", headers=hdrs).json()
        assert app_after["completedDocuments"] == 1
        assert app_after["readinessScore"] > 0
    finally:
        if app_id:
            client.delete(f"/api/applications/{app_id}", headers=hdrs)
        main.users_db.pop(owner_id, None)
        main.users_db.pop(other_id, None)
        main.users_db.pop(rev_id, None)


def test_foreign_manufacturer_regulatory_profile_and_air_boundaries(client):
    uid, hdrs = _create_user_and_token("Manufacturer")
    app1 = app2 = None
    try:
        # Foreign manufacturer under unspecified/generic scheme: AIR not assumed mandatory
        r1 = client.post(
            "/api/applications",
            json={
                "productName": "Industrial Gasket",
                "productCategory": "Mechanical Components",
                "manufacturer": "EuroSeal GmbH",
                "countryOfOrigin": "Germany",
                "countryOfManufacture": "Germany",
                "factoryLocation": "Munich, Germany",
                "certificationScheme": "Under Determination",
                "description": "Industrial sealing gasket",
            },
            headers=hdrs,
        )
        assert r1.status_code == 200
        app1 = r1.json()["id"]
        d1 = client.get(f"/api/applications/{app1}", headers=hdrs).json()
        assert d1["regulatoryProfile"]["airApplicability"] == "DETERMINE_BY_SCHEME"
        assert d1["regulatoryProfile"]["qcoApplicability"] == "UNVERIFIED_REQUIRES_OFFICIAL_CHECK"

        # Foreign manufacturer under CRS / Scheme II: AIR verification requirement added
        r2 = client.post(
            "/api/applications",
            json={
                "productName": "LED Driver",
                "productCategory": "Lighting",
                "manufacturer": "Shenzhen Light Co",
                "countryOfOrigin": "China",
                "countryOfManufacture": "China",
                "certificationScheme": "Scheme II (CRS)",
                "description": "CRS foreign application",
            },
            headers=hdrs,
        )
        assert r2.status_code == 200
        app2 = r2.json()["id"]
        reqs2 = client.get(f"/api/applications/{app2}/requirements", headers=hdrs).json()
        assert any("Authorised Indian Representative" in r["title"] for r in reqs2)
    finally:
        if app1:
            client.delete(f"/api/applications/{app1}", headers=hdrs)
        if app2:
            client.delete(f"/api/applications/{app2}", headers=hdrs)
        main.users_db.pop(uid, None)


def test_security_malicious_pdf_path_traversal_and_oversized_upload(client):
    uid, hdrs = _create_user_and_token("Manufacturer")
    app_id = None
    try:
        res = client.post(
            "/api/applications",
            json={
                "productName": "Security Test Lamp",
                "productCategory": "Lighting",
                "manufacturer": "QA Org",
                "countryOfOrigin": "India",
                "description": "Security test",
            },
            headers=hdrs,
        )
        app_id = res.json()["id"]

        # Malicious PDF marker (/JavaScript + path traversal filename)
        mal_pdf = _pdf_bytes("PRODUCT TECHNICAL DATA SHEET\nProduct Name: Security Test Lamp\nManufacturer: QA Org") + b"\n/JavaScript (app.alert(1))"
        up = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("../../evil_payload.pdf", io.BytesIO(mal_pdf), "application/pdf")},
            headers=hdrs,
        )
        assert up.status_code == 200
        doc = up.json()
        assert ".." not in os.path.basename(doc["filePath"])
        assert any("/JavaScript" in w for w in doc["intelligence"]["extraction"]["securityWarnings"])

        # Duplicate upload rejected -> 409
        dup = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("dup.pdf", io.BytesIO(mal_pdf), "application/pdf")},
            headers=hdrs,
        )
        assert dup.status_code == 409

        # Oversized upload (> 15MB) rejected -> 400
        big = b"%PDF-1.4\n" + (b"0" * (16 * 1024 * 1024))
        oversized = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification"},
            files={"file": ("big.pdf", io.BytesIO(big), "application/pdf")},
            headers=hdrs,
        )
        assert oversized.status_code == 400
    finally:
        if app_id:
            client.delete(f"/api/applications/{app_id}", headers=hdrs)
        main.users_db.pop(uid, None)


def test_ocr_robustness_rotation_multipage_and_corrupt_inputs():
    with tempfile.TemporaryDirectory() as tmp:
        # 90-degree rotated scan image
        img = Image.new("RGB", (900, 300), "white")
        draw = ImageDraw.Draw(img)
        draw.text((30, 50), "GOODS AND SERVICES TAX CERTIFICATE", fill="black")
        draw.text((30, 110), "GSTIN: 27AABCU9603R1ZM", fill="black")
        rot_path = os.path.join(tmp, "rot90.png")
        img.rotate(90, expand=True).save(rot_path)

        t0 = time.perf_counter()
        res_rot = extract_document_content(rot_path, "rot90.png")
        dur = time.perf_counter() - t0
        assert res_rot["ocrUsed"] is True
        assert res_rot["extractionStatus"] in ("SUCCESS", "PARTIAL")
        assert dur < 15.0

        # Empty 0-byte PDF
        empty_path = os.path.join(tmp, "empty.pdf")
        open(empty_path, "wb").close()
        assert extract_document_content(empty_path, "empty.pdf")["extractionStatus"] == "FAILED"
