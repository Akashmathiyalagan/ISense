import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import main as main_module
from rag.conversation import ConversationStore
from registration_store import RegistrationStore
from security import create_access_token, hash_password
from whatsapp_linking import WhatsAppLinkStore


@pytest.fixture
def stage1_env(tmp_path, monkeypatch):
    reg_db = str(tmp_path / "registration.sqlite3")
    wa_db = str(tmp_path / "whatsapp_links.sqlite3")
    conv_file = str(tmp_path / "conversations.json")
    upload_dir = str(tmp_path / "applicant_uploads")
    os.makedirs(upload_dir, exist_ok=True)

    reg_store = RegistrationStore(db_path=reg_db)
    wa_store = WhatsAppLinkStore(db_path=wa_db)
    conv_store = ConversationStore(conv_file)

    monkeypatch.setattr(main_module, "registration_store", reg_store)
    monkeypatch.setattr(main_module, "whatsapp_link_store", wa_store)
    monkeypatch.setattr(main_module, "conversation_store", conv_store)
    monkeypatch.setattr(main_module.conversational_assistant, "store", conv_store)
    monkeypatch.setattr(main_module, "APPLICANT_UPLOADS_DIR", upload_dir)
    monkeypatch.setattr(main_module, "save_state_strict", lambda: None)
    monkeypatch.setattr(main_module, "save_state", lambda: None)
    monkeypatch.setattr(main_module, "save_reset_tokens", lambda t: None)

    orig_users = dict(main_module.users_db)
    orig_apps = list(main_module.applications_db)
    orig_reqs = dict(main_module.requirements_db)
    orig_docs = list(main_module.documents_db)
    orig_acts = list(main_module.activities_db)
    orig_sessions = dict(main_module.sessions_db)

    u1_id, u2_id, rev_id = "usr-s1-1", "usr-s1-2", "usr-s1-rev"
    main_module.users_db[u1_id] = {
        "id": u1_id, "fullName": "Mfg One", "email": "mfg1@example.com",
        "passwordHash": hash_password("Pass1@2026"), "phone": "+919870000001",
        "userType": "Manufacturer", "organisation": "Mfg One Co",
        "emailVerified": True, "whatsappVerified": True, "accountStatus": "active",
    }
    main_module.users_db[u2_id] = {
        "id": u2_id, "fullName": "Mfg Two", "email": "mfg2@example.com",
        "passwordHash": hash_password("Pass2@2026"), "phone": "+919870000002",
        "userType": "Manufacturer", "organisation": "Mfg Two Co",
        "emailVerified": True, "whatsappVerified": True, "accountStatus": "active",
    }
    main_module.users_db[rev_id] = {
        "id": rev_id, "fullName": "BIS Reviewer", "email": "rev@example.com",
        "passwordHash": hash_password("RevPass@2026"), "phone": "+919870000003",
        "userType": "Reviewer", "role": "reviewer", "organisation": "BIS Audit",
        "emailVerified": True, "whatsappVerified": True, "accountStatus": "active",
    }

    # Legacy APP-LEGACY-99 owned by u2
    main_module.applications_db.append({
        "id": "APP-LEGACY-99", "userId": u2_id, "productName": "Legacy LED",
        "productCategory": "Lighting & Electrotechnical", "manufacturer": "Mfg Two Co",
        "countryOfOrigin": "India", "description": "Legacy app",
        "standardCode": "IS 16102 (Part 1) : 2012", "standardTitle": "LED Lamps",
        "status": "Documents Pending", "progress": 0, "totalDocuments": 1, "completedDocuments": 0,
    })
    main_module.requirements_db["APP-LEGACY-99"] = [{
        "id": "req-APP-LEGACY-99-1", "applicationId": "APP-LEGACY-99",
        "title": "Product Technical Data Sheet", "status": "pending",
        "documentStatus": "NOT UPLOADED", "verificationStatus": "NOT UPLOADED",
    }]

    t1, s1 = create_access_token(u1_id)
    t2, s2 = create_access_token(u2_id)
    tr, sr = create_access_token(rev_id)
    main_module.sessions_db[s1] = u1_id
    main_module.sessions_db[s2] = u2_id
    main_module.sessions_db[sr] = rev_id

    yield {
        "client": TestClient(main_module.app),
        "u1_id": u1_id, "u2_id": u2_id, "rev_id": rev_id,
        "h1": {"Authorization": f"Bearer {t1}"},
        "h2": {"Authorization": f"Bearer {t2}"},
        "hr": {"Authorization": f"Bearer {tr}"},
        "upload_dir": upload_dir,
    }

    main_module.users_db.clear()
    main_module.users_db.update(orig_users)
    main_module.applications_db[:] = orig_apps
    main_module.requirements_db.clear()
    main_module.requirements_db.update(orig_reqs)
    main_module.documents_db[:] = orig_docs
    main_module.activities_db[:] = orig_acts
    main_module.sessions_db.clear()
    main_module.sessions_db.update(orig_sessions)


def _create_app(client, headers, name):
    return client.post("/api/applications", json={
        "productName": name,
        "productCategory": "Electronics & IT Products",
        "manufacturer": "Test Co",
        "countryOfOrigin": "India",
        "description": "Test desc",
        "standardCode": "IS 13252 (Part 1) : 2010",
        "standardTitle": "IT Equipment",
    }, headers=headers)


def test_concurrent_unique_app_ids_and_isolation(stage1_env):
    client = stage1_env["client"]

    def make(args):
        hdr, name = args
        r = _create_app(client, hdr, name)
        assert r.status_code == 200
        return r.json()["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(make, [
            (stage1_env["h1"], "Laptop A"),
            (stage1_env["h2"], "Laptop B"),
            (stage1_env["h1"], "Laptop C"),
            (stage1_env["h2"], "Laptop D"),
        ]))

    assert len(set(ids)) == 4
    assert all(aid.startswith("APP-") and len(aid) == 12 for aid in ids)
    assert "APP-LEGACY-99" not in ids

    # Requirements and upload isolation + legacy APP-LEGACY-99 works
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    up1 = client.post(
        "/api/documents/upload",
        data={"applicationId": ids[0], "category": "Product Technical Data Sheet"},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        headers=stage1_env["h1"],
    )
    assert up1.status_code == 200
    doc1_id = up1.json()["id"]
    assert os.path.isdir(os.path.join(stage1_env["upload_dir"], ids[0]))

    # Cross-user access blocked
    assert client.get(f"/api/applications/{ids[0]}/requirements", headers=stage1_env["h2"]).status_code == 403
    assert client.get(f"/api/documents/{doc1_id}/download", headers=stage1_env["h2"]).status_code == 403

    # Legacy APP-LEGACY-99 upload works for u2
    up_leg = client.post(
        "/api/documents/upload",
        data={"applicationId": "APP-LEGACY-99", "category": "Product Technical Data Sheet"},
        files={"file": ("leg.pdf", pdf, "application/pdf")},
        headers=stage1_env["h2"],
    )
    assert up_leg.status_code == 200

    # Account deletion of u1 does NOT touch u2's apps or legacy APP-LEGACY-99
    assert client.request("DELETE", "/api/auth/account", json={"password": "Pass1@2026", "confirmation": "DELETE"}, headers=stage1_env["h1"]).status_code == 200
    assert any(a["id"] == "APP-LEGACY-99" for a in main_module.applications_db)
    assert "APP-LEGACY-99" in main_module.requirements_db
    assert any(a["id"] == ids[1] for a in main_module.applications_db)


def test_document_verification_permissions_and_transitions(stage1_env):
    client = stage1_env["client"]
    app_id = _create_app(client, stage1_env["h1"], "Laptop Perm").json()["id"]
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    doc = client.post(
        "/api/documents/upload",
        data={"applicationId": app_id, "category": "Product Technical Data Sheet"},
        files={"file": ("spec.pdf", pdf, "application/pdf")},
        headers=stage1_env["h1"],
    ).json()
    doc_id = doc["id"]

    # Manufacturer CANNOT mark Verified, Rejected, or Resubmission Required
    for forbidden in ("Verified", "Rejected", "Resubmission Required"):
        r_forb = client.patch(f"/api/documents/{doc_id}", json={"status": forbidden}, headers=stage1_env["h1"])
        assert r_forb.status_code == 403

    # Manufacturer CAN move own doc to Under Review, and cannot touch u2's doc
    assert client.patch(f"/api/documents/{doc_id}", json={"status": "Under Review"}, headers=stage1_env["h1"]).status_code == 200
    assert client.patch(f"/api/documents/{doc_id}", json={"status": "Under Review"}, headers=stage1_env["h2"]).status_code == 403

    # Authorised reviewer CAN reject and verify
    r_rej = client.patch(f"/api/documents/{doc_id}", json={"status": "Rejected", "note": "Blurry schematic"}, headers=stage1_env["hr"])
    assert r_rej.status_code == 200
    assert r_rej.json()["status"] == "Rejected"
    assert r_rej.json()["verifiedBy"] == stage1_env["rev_id"]

    r_ver = client.patch(f"/api/documents/{doc_id}", json={"status": "Verified", "note": "Approved"}, headers=stage1_env["hr"])
    assert r_ver.status_code == 200
    assert r_ver.json()["status"] == "Verified"


def test_persistence_failure_rollbacks(stage1_env, monkeypatch):
    client = stage1_env["client"]
    app_id = _create_app(client, stage1_env["h1"], "Laptop Rollback").json()["id"]
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    doc = client.post(
        "/api/documents/upload",
        data={"applicationId": app_id, "category": "Product Technical Data Sheet"},
        files={"file": ("ok.pdf", pdf, "application/pdf")},
        headers=stage1_env["h1"],
    ).json()
    doc_id = doc["id"]

    # Simulate save_state_strict failure
    monkeypatch.setattr(main_module, "save_state_strict", lambda: (_ for _ in ()).throw(OSError("Disk full")))

    # 1. Application creation rollback
    apps_before = len(main_module.applications_db)
    assert _create_app(client, stage1_env["h1"], "Should Rollback").status_code == 500
    assert len(main_module.applications_db) == apps_before

    # 2. Document upload rollback
    docs_before = len(main_module.documents_db)
    pdf2 = b"%PDF-1.4\n2 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    assert client.post(
        "/api/documents/upload",
        data={"applicationId": app_id, "category": "Manufacturer Incorporation & License"},
        files={"file": ("fail.pdf", pdf2, "application/pdf")},
        headers=stage1_env["h1"],
    ).status_code == 500
    assert len(main_module.documents_db) == docs_before

    # 3. Document deletion rollback
    assert client.delete(f"/api/documents/{doc_id}", headers=stage1_env["h1"]).status_code == 500
    assert any(d["id"] == doc_id for d in main_module.documents_db)
