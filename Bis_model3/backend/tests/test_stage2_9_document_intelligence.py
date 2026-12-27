import io
import os
import uuid
import tempfile
import pytest
from fastapi.testclient import TestClient

import main
from document_intelligence import (
    classify_document,
    extract_document_content,
    extract_structured_fields,
    match_document_to_requirement,
    check_cross_document_consistency,
    compute_validation_decision,
    validate_regulatory_alignment,
    verify_document_authenticity,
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


def test_resume_uploaded_as_technical_datasheet_rejected_and_blocks_readiness(client):
    owner_id, hdrs = _create_user_and_token("Manufacturer")
    app_id = None
    try:
        res = client.post(
            "/api/applications",
            json={
                "productName": "Wireless Keyboard",
                "productCategory": "Electronics & IT Equipment",
                "manufacturer": "Acme Electronics Pvt Ltd",
                "countryOfOrigin": "India",
                "description": "Stage 2.9 resume rejection test",
                "standards": ["IS 13252 (Part 1)"],
            },
            headers=hdrs,
        )
        assert res.status_code in (200, 201)
        app_id = res.json()["id"]
        reqs = client.get(f"/api/applications/{app_id}/requirements", headers=hdrs).json()
        req_id = reqs[0]["id"]

        resume_pdf = _pdf_bytes(
            "CURRICULUM VITAE\n"
            "Work Experience: Software Engineer 2022-2025\n"
            "Education Qualification: B.Tech Computer Science CGPA 8.7\n"
            "Technical Skills: Python, React, SQL\n"
            "linkedin.com/in/candidate"
        )
        up = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": req_id},
            files={"file": ("candidate_profile.pdf", io.BytesIO(resume_pdf), "application/pdf")},
            headers=hdrs,
        )
        assert up.status_code == 200
        doc = up.json()
        assert doc["validationStatus"] == "REJECTED_AS_UNSUITABLE"
        assert doc["intelligence"]["classification"]["isUnsuitable"] is True
        assert doc["intelligence"]["decision"]["canSatisfyRequirement"] is False

        app_after = client.get(f"/api/applications/{app_id}", headers=hdrs).json()
        assert app_after["readinessScore"] == 0
        assert app_after["completedDocuments"] == 0
    finally:
        if app_id:
            client.delete(f"/api/applications/{app_id}", headers=hdrs)
        main.users_db.pop(owner_id, None)


def test_valid_datasheet_wrong_mfg_wrong_model_wrong_std_and_metadata_correction(client):
    owner_id, hdrs = _create_user_and_token("Manufacturer")
    rev_id, rev_hdrs = _create_user_and_token("Reviewer")
    app_id = None
    try:
        res = client.post(
            "/api/applications",
            json={
                "productName": "Smart LED Bulb",
                "productCategory": "Lighting",
                "manufacturer": "Lumina Tech Pvt Ltd",
                "modelNumber": "LT-9W-PRO",
                "countryOfOrigin": "India",
                "description": "Stage 2.9 datasheet and mismatch test",
                "standards": ["IS 16102 (Part 1)"],
            },
            headers=hdrs,
        )
        assert res.status_code in (200, 201)
        app_id = res.json()["id"]
        reqs = client.get(f"/api/applications/{app_id}/requirements", headers=hdrs).json()
        req_id = reqs[0]["id"]

        # 1. Valid datasheet matching product/manufacturer/model/standard
        valid_pdf = _pdf_bytes(
            "PRODUCT TECHNICAL DATA SHEET\n"
            "Product Name: Smart LED Bulb\n"
            "Manufacturer: Lumina Tech Pvt Ltd\n"
            "Model No: LT-9W-PRO\n"
            "Electrical Ratings: 230V AC, 50Hz, 9W\n"
            "Referenced Standards: IS 16102 (Part 1)\n"
            "Version: 1.2\n"
            "Date: 2026-02-10"
        )
        up1 = client.post(
            "/api/documents/upload",
            data={"applicationId": app_id, "category": "Product Specification", "requirementId": req_id},
            files={"file": ("lt9w_datasheet.pdf", io.BytesIO(valid_pdf), "application/pdf")},
            headers=hdrs,
        )
        assert up1.status_code == 200
        d1 = up1.json()
        assert d1["detectedType"] == "Product Technical Data Sheet"
        assert d1["validationStatus"] in ("VALIDATION_PASSED", "VALIDATION_PASSED_WITH_WARNINGS")
        assert d1["intelligence"]["extractedFields"]["modelNumber"]["value"] == "LT-9W-PRO"
        assert d1["intelligence"]["extractedFields"]["modelNumber"]["sourcePage"] == 1
        assert d1["intelligence"]["authenticityVerification"]["authenticityStatus"] == "AUTHENTICITY_NOT_VERIFIED"

        # 2. Metadata correction preserves original extracted value & appends history
        corr = client.patch(
            f"/api/documents/{d1['id']}/metadata",
            json={"corrections": {"documentVersion": "1.3"}, "note": "Updated revision"},
            headers=hdrs,
        )
        assert corr.status_code == 200
        corr_intel = corr.json()["intelligence"]
        assert corr_intel["extractedFields"]["documentVersion"]["value"] == "1.2"
        assert corr_intel["userCorrectedFields"]["documentVersion"] == "1.3"
        assert len(corr_intel["correctionHistory"]) == 1

        # 3. Cross-account access blocked
        other_id, other_hdrs = _create_user_and_token("Manufacturer")
        try:
            assert client.post(f"/api/documents/{d1['id']}/analyze", headers=other_hdrs).status_code == 403
        finally:
            main.users_db.pop(other_id, None)

        # 4. Wrong manufacturer / model / standard in test report triggers ACTION_REQUIRED
        if len(reqs) > 1:
            wrong_report = _pdf_bytes(
                "LABORATORY TEST REPORT\n"
                "Laboratory Name: Central Testing Lab\n"
                "Report No: CTL-2026-8841\n"
                "Applicant: Other Corp Ltd\n"
                "Product Description: Smart LED Bulb\n"
                "Model No: WRONG-99\n"
                "Test Standard: IS 9999\n"
                "Overall Result: PASS"
            )
            up2 = client.post(
                "/api/documents/upload",
                data={"applicationId": app_id, "category": "Test Report", "requirementId": reqs[1]["id"]},
                files={"file": ("wrong_report.pdf", io.BytesIO(wrong_report), "application/pdf")},
                headers=hdrs,
            )
            assert up2.status_code == 200
            d2 = up2.json()
            assert d2["validationStatus"] == "ACTION_REQUIRED"
            assert d2["intelligence"]["decision"]["canSatisfyRequirement"] is False

        # 5. Reviewer can override & verify valid doc
        ver = client.patch(
            f"/api/documents/{d1['id']}",
            json={"status": "Verified", "note": "Verified against application spec."},
            headers=rev_hdrs,
        )
        assert ver.status_code == 200
    finally:
        if app_id:
            client.delete(f"/api/applications/{app_id}", headers=hdrs)
        main.users_db.pop(owner_id, None)
        main.users_db.pop(rev_id, None)


def test_corrupt_pdf_expired_cert_and_scanned_image_ocr():
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Corrupt PDF
        corrupt_path = os.path.join(tmp, "corrupt.pdf")
        with open(corrupt_path, "wb") as f:
            f.write(b"%PDF-1.4\n%%CORRUPT_GARBAGE_BYTES")
        ext_corrupt = extract_document_content(corrupt_path, "corrupt.pdf")
        assert ext_corrupt["extractionStatus"] == "FAILED"

        # 2. Scanned image OCR (Pillow-generated PNG with clear text)
        from PIL import Image, ImageDraw
        img_path = os.path.join(tmp, "scan_gst.png")
        img = Image.new("RGB", (900, 300), "white")
        draw = ImageDraw.Draw(img)
        draw.text((30, 40), "GOODS AND SERVICES TAX REGISTRATION CERTIFICATE", fill="black")
        draw.text((30, 90), "Legal Name: Acme Electronics Pvt Ltd", fill="black")
        draw.text((30, 140), "GSTIN: 29ABCDE1234F1Z5", fill="black")
        img.save(img_path)

        ext_img = extract_document_content(img_path, "scan_gst.png")
        assert ext_img["ocrUsed"] is True
        assert ext_img["extractionStatus"] in ("SUCCESS", "PARTIAL")
        assert "GST" in ext_img["fullText"].upper() or "29ABCDE1234F1Z5" in ext_img["fullText"]

    # 3. Expired BIS certificate triggers ACTION_REQUIRED
    expired_pages = [{
        "pageNumber": 1,
        "text": (
            "BUREAU OF INDIAN STANDARDS\n"
            "Licence No: CM/L-1234567\n"
            "Manufacturer: Acme Electronics Pvt Ltd\n"
            "Product: Wireless Keyboard\n"
            "Standard: IS 13252 (Part 1)\n"
            "Valid Upto: 2020-01-15"
        ),
        "method": "pdf_text",
        "unreadable": False,
    }]
    cls = classify_document(expired_pages[0]["text"], "bis_licence.pdf", "Legal Mandate")
    fields = extract_structured_fields(cls["predictedType"], expired_pages)
    match = match_document_to_requirement(
        {"id": "doc-exp", "category": "Legal Mandate"},
        {"id": "APP-1", "productName": "Wireless Keyboard", "manufacturer": "Acme Electronics Pvt Ltd", "standards": ["IS 13252 (Part 1)"]},
        {"id": "req-1", "title": "BIS Certificate or Licence"},
        cls,
        fields,
        expired_pages[0]["text"],
    )
    assert any("expired" in m.lower() for m in match["mismatches"])
    dec = compute_validation_decision(
        {"extractionStatus": "SUCCESS", "extractionLimitations": [], "securityWarnings": []},
        cls,
        match,
        {"hasMaterialConflict": False, "findings": []},
        {"status": "REGULATORY_VERIFICATION_UNAVAILABLE", "note": "Unavailable"},
        {"authenticityStatus": "AUTHENTICITY_NOT_VERIFIED"},
    )
    assert dec["validationStatus"] == "ACTION_REQUIRED"
    assert dec["canSatisfyRequirement"] is False


def test_cross_document_consistency_minor_format_vs_material_conflict():
    d1 = {
        "id": "d1",
        "fileName": "ds.pdf",
        "sha256": "aaa",
        "intelligence": {"extractedFields": {"manufacturer": {"value": "Acme Tech Pvt. Ltd."}, "modelNumber": {"value": "X100"}}},
    }
    d2_minor = {
        "id": "d2",
        "fileName": "tr.pdf",
        "sha256": "bbb",
        "intelligence": {"extractedFields": {"applicantManufacturer": {"value": "Acme Tech Private Limited"}, "modelNumber": {"value": "X100"}}},
    }
    res_minor = check_cross_document_consistency([d1, d2_minor])
    assert res_minor["hasMaterialConflict"] is False
    assert any(f["status"] == "MINOR_FORMAT_DIFFERENCE" for f in res_minor["findings"])

    d3_conflict = {
        "id": "d3",
        "fileName": "other.pdf",
        "sha256": "ccc",
        "intelligence": {"extractedFields": {"manufacturer": {"value": "Completely Different Co"}, "modelNumber": {"value": "Z999"}}},
    }
    res_conflict = check_cross_document_consistency([d1, d3_conflict])
    assert res_conflict["hasMaterialConflict"] is True
    assert any(f["status"] == "MATERIAL_CONFLICT" for f in res_conflict["findings"])


def test_labelled_evaluation_dataset_metrics():
    """
    Evaluate Stage 2.9 classification, extraction, matching, FAR, FRR, and abstention
    on a separate labelled evaluation dataset.
    """
    eval_cases = [
        ("Product Technical Data Sheet", True, "ds.pdf", "Product Specification",
         "PRODUCT TECHNICAL DATA SHEET\nProduct Name: Laptop\nManufacturer: Acme Pvt Ltd\nModel No: L14\nElectrical Ratings: 19V DC, 3.42A\nIS 13252 (Part 1)"),
        ("Laboratory Test Report", True, "lab.pdf", "Test Report",
         "NABL ACCREDITED LABORATORY TEST REPORT\nLaboratory Name: CPRI Lab\nReport No: LAB-2026-01\nApplicant: Acme Pvt Ltd\nModel No: L14\nTest Standard: IS 13252 (Part 1)\nOverall Result: PASS"),
        ("Manufacturer Incorporation Certificate", True, "inc.pdf", "Manufacturer Certificate",
         "CERTIFICATE OF INCORPORATION\nMinistry of Corporate Affairs\nCIN: U12345KA2020PTC123456\nCompany Name: Acme Pvt Ltd"),
        ("Factory Licence", True, "fac.pdf", "Manufacturer Certificate",
         "FACTORY LICENCE\nLicence to Work a Factory under Factories Act\nCompany Name: Acme Pvt Ltd\nRegistration No: FAC-991\nValid Upto: 2028-12-31"),
        ("GST Registration", True, "gst.pdf", "Manufacturer Certificate",
         "GOODS AND SERVICES TAX\nForm GST REG-06\nLegal Name: Acme Pvt Ltd\nGSTIN: 29ABCDE1234F1Z5"),
        ("BIS Certificate or Licence", True, "bis.pdf", "Legal Mandate",
         "BUREAU OF INDIAN STANDARDS\nGrant of Licence CM/L-8877665\nManufacturer: Acme Pvt Ltd\nIndian Standard: IS 13252 (Part 1)\nValid Upto: 2028-06-30"),
        ("Other Supporting Document", False, "resume.pdf", "Product Specification",
         "CURRICULUM VITAE\nWork Experience: Analyst\nEducation Qualification: B.E.\nTechnical Skills: Excel\nCGPA: 8.2"),
        ("Other Supporting Document", False, "blank_scan.pdf", "Product Specification",
         "scan"),
    ]

    app = {"id": "APP-EVAL", "productName": "Laptop", "manufacturer": "Acme Pvt Ltd", "modelNumber": "L14", "standards": ["IS 13252 (Part 1)"]}
    correct_cls = 0
    false_accepts = 0
    false_rejects = 0
    abstentions = 0
    negatives = 0
    positives = 0

    for expected_type, should_match, fname, sel_cat, text in eval_cases:
        cls = classify_document(text, fname, sel_cat)
        if cls["predictedType"] == expected_type:
            correct_cls += 1
        if cls["confidence"] < 0.35 and not cls["isUnsuitable"]:
            abstentions += 1

        pages = [{"pageNumber": 1, "text": text, "method": "pdf_text", "unreadable": False}]
        fields = extract_structured_fields(cls["predictedType"], pages)
        req_match = match_document_to_requirement(
            {"id": fname, "category": sel_cat}, app, {"id": "r1", "title": sel_cat}, cls, fields, text
        )
        dec = compute_validation_decision(
            {"extractionStatus": "SUCCESS" if len(text) >= 20 else "FAILED", "extractionLimitations": [], "securityWarnings": []},
            cls, req_match, {"hasMaterialConflict": False, "findings": []},
            {"status": "REGISTRY_RECORD_MATCHED", "note": "ok"}, {"authenticityStatus": "AUTHENTICITY_NOT_VERIFIED"},
        )
        accepted = dec["canSatisfyRequirement"]
        if should_match:
            positives += 1
            if not accepted:
                false_rejects += 1
        else:
            negatives += 1
            if accepted:
                false_accepts += 1

    cls_accuracy = correct_cls / len(eval_cases)
    far = false_accepts / negatives if negatives else 0.0
    frr = false_rejects / positives if positives else 0.0
    assert cls_accuracy >= 0.85
    assert far == 0.0
    assert frr == 0.0
    assert abstentions >= 1
