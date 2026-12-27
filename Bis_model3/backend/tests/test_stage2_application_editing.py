import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import main as main_module
from rag.conversation import ConversationStore
from registration_store import RegistrationStore
from security import create_access_token, hash_password
from whatsapp_linking import WhatsAppLinkStore


@pytest.fixture
def s2_env(tmp_path, monkeypatch):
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
    orig_revs = dict(main_module.application_revisions_db)
    orig_res = dict(main_module.ai_research_history_db)

    u1_id, u2_id, rev_id = "usr-s2-1", "usr-s2-2", "usr-s2-rev"
    main_module.users_db[u1_id] = {
        "id": u1_id, "fullName": "Owner One", "email": "s2owner@example.com",
        "passwordHash": hash_password("Pass1@2026"), "phone": "+919870000011",
        "userType": "Manufacturer", "organisation": "Owner Co",
        "emailVerified": True, "whatsappVerified": True, "accountStatus": "active",
    }
    main_module.users_db[u2_id] = {
        "id": u2_id, "fullName": "Other Mfg", "email": "s2other@example.com",
        "passwordHash": hash_password("Pass2@2026"), "phone": "+919870000012",
        "userType": "Manufacturer", "organisation": "Other Co",
        "emailVerified": True, "whatsappVerified": True, "accountStatus": "active",
    }
    main_module.users_db[rev_id] = {
        "id": rev_id, "fullName": "BIS Reviewer", "email": "s2rev@example.com",
        "passwordHash": hash_password("RevPass@2026"), "phone": "+919870000013",
        "userType": "Reviewer", "role": "reviewer", "organisation": "BIS Audit",
        "emailVerified": True, "whatsappVerified": True, "accountStatus": "active",
    }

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
    main_module.application_revisions_db.clear()
    main_module.application_revisions_db.update(orig_revs)
    main_module.ai_research_history_db.clear()
    main_module.ai_research_history_db.update(orig_res)


def _create_app(client, headers):
    r = client.post("/api/applications", json={
        "productName": "Smart LED Bulb 9W",
        "productCategory": "Lighting & Electrotechnical",
        "manufacturer": "Owner Co",
        "countryOfOrigin": "India",
        "description": "9W AC LED bulb",
        "standardCode": "IS 16102 (Part 1) : 2012",
        "standardTitle": "Self-Ballasted LED-Lamps",
    }, headers=headers)
    assert r.status_code == 200
    return r.json()


def test_edit_authorization_validation_and_optimistic_concurrency(s2_env, monkeypatch):
    client = s2_env["client"]
    app = _create_app(client, s2_env["h1"])
    app_id = app["id"]
    assert app["version"] == 1

    # Unauthenticated, cross-user, missing app
    assert client.patch(f"/api/applications/{app_id}", json={"version": 1, "description": "x"}).status_code == 401
    assert client.patch(f"/api/applications/{app_id}", json={"version": 1, "description": "x"}, headers=s2_env["h2"]).status_code == 403
    assert client.patch("/api/applications/APP-NOPE", json={"version": 1, "description": "x"}, headers=s2_env["h1"]).status_code == 404

    # Unsupported / privileged fields rejected (extra="forbid" -> 422)
    assert client.patch(f"/api/applications/{app_id}", json={"version": 1, "userId": s2_env["u2_id"]}, headers=s2_env["h1"]).status_code == 422
    assert client.patch(f"/api/applications/{app_id}", json={"version": 1, "status": "Completed"}, headers=s2_env["h1"]).status_code == 422
    # Empty required field rejected (422)
    assert client.patch(f"/api/applications/{app_id}", json={"version": 1, "productName": ""}, headers=s2_env["h1"]).status_code == 422

    # Unrelated edit (countryOfOrigin) increments version WITHOUT invalidating AI research
    r_unrel = client.patch(
        f"/api/applications/{app_id}",
        json={"version": 1, "countryOfOrigin": "Japan", "changeReason": "Updated origin"},
        headers=s2_env["h1"],
    )
    assert r_unrel.status_code == 200
    assert r_unrel.json()["version"] == 2
    assert r_unrel.json()["id"] == app_id
    assert r_unrel.json()["aiResearchStatus"] == "not_run"

    # Stale concurrent update using version=1 -> 409 Conflict
    r_stale = client.patch(
        f"/api/applications/{app_id}",
        json={"version": 1, "description": "Stale overwrite"},
        headers=s2_env["h1"],
    )
    assert r_stale.status_code == 409

    # Persistence failure rolls back version & fields
    monkeypatch.setattr(main_module, "save_state_strict", lambda: (_ for _ in ()).throw(OSError("Disk full")))
    assert client.patch(f"/api/applications/{app_id}", json={"version": 2, "productName": "Should Rollback"}, headers=s2_env["h1"]).status_code == 500
    app_after_fail = client.get(f"/api/applications/{app_id}", headers=s2_env["h1"]).json()
    assert app_after_fail["version"] == 2
    assert app_after_fail["productName"] == "Smart LED Bulb 9W"


def test_ai_research_requirements_and_document_impact_on_edit(s2_env):
    client = s2_env["client"]
    app = _create_app(client, s2_env["h1"])
    app_id = app["id"]

    # Upload & reviewer-verify a document at v1
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    doc = client.post(
        "/api/documents/upload",
        data={"applicationId": app_id, "category": "Product Technical Data Sheet"},
        files={"file": ("spec.pdf", pdf, "application/pdf")},
        headers=s2_env["h1"],
    ).json()
    doc_id = doc["id"]
    orig_sha = doc["sha256"]
    assert client.patch(f"/api/documents/{doc_id}", json={"status": "Verified", "note": "V1 OK"}, headers=s2_env["hr"]).status_code == 200

    # Run initial AI research at v1
    with patch.object(main_module.rag_engine, "answer_query", return_value={"content": "V1 LED lamp research", "sources": [{"documentRef": "IS 16102"}], "confidence": 0.9, "insufficient_evidence": False, "warnings": []}):
        r_res1 = client.post(f"/api/applications/{app_id}/research/refresh", headers=s2_env["h1"])
    assert r_res1.status_code == 200
    assert r_res1.json()["latest"]["applicationVersion"] == 1

    # Edit product description & standard -> v2 -> invalidates AI, invalidates reqs, flags doc for re-review
    r_edit = client.patch(
        f"/api/applications/{app_id}",
        json={
            "version": 1,
            "productName": "Office Laptop 14-inch",
            "productCategory": "Electronics & IT Products",
            "description": "Portable laptop with AC adapter",
            "standardCode": "IS 13252 (Part 1) : 2010",
            "standardTitle": "IT Equipment Safety",
            "changeReason": "Product scope corrected",
        },
        headers=s2_env["h1"],
    )
    assert r_edit.status_code == 200
    assert r_edit.json()["version"] == 2
    assert r_edit.json()["aiResearchStatus"] == "outdated"
    assert r_edit.json()["requirementsStatus"] == "refresh_required"

    # Version history records previous & new values
    revs = client.get(f"/api/applications/{app_id}/revisions", headers=s2_env["h1"]).json()
    assert len(revs) == 1
    assert revs[0]["version"] == 2
    assert revs[0]["changes"]["standardCode"]["previous"] == "IS 16102 (Part 1) : 2012"
    assert revs[0]["changes"]["standardCode"]["new"] == "IS 13252 (Part 1) : 2010"

    # Document preserved (file, SHA-256, Verified status, verifiedBy) AND flagged for re-review; manufacturer still cannot self-verify
    docs_after = client.get(f"/api/applications/{app_id}/documents", headers=s2_env["h1"]).json()
    assert docs_after[0]["sha256"] == orig_sha
    assert docs_after[0]["status"] == "Verified"
    assert docs_after[0]["verifiedBy"] == s2_env["rev_id"]
    assert docs_after[0]["needsReReview"] is True
    assert client.patch(f"/api/documents/{doc_id}", json={"status": "Verified"}, headers=s2_env["h1"]).status_code == 403

    # Regenerate requirements at v2 -> preserves uploaded/verified requirement & adds new IS 13252 requirements
    reqs_regen = client.post(f"/api/applications/{app_id}/requirements/regenerate", headers=s2_env["h1"]).json()
    assert any(r["title"] == "Product Technical Data Sheet" and r["documentId"] == doc_id for r in reqs_regen)
    assert any(r.get("generatedAtVersion") == 2 for r in reqs_regen)

    # Refresh AI research at v2 -> retains v1 in history as outdated
    with patch.object(main_module.rag_engine, "answer_query", return_value={"content": "V2 IT equipment research", "sources": [{"documentRef": "IS 13252"}], "confidence": 0.92, "insufficient_evidence": False, "warnings": []}):
        r_res2 = client.post(f"/api/applications/{app_id}/research/refresh", headers=s2_env["h1"])
    assert r_res2.status_code == 200
    hist = r_res2.json()["history"]
    assert len(hist) == 2
    assert hist[0]["applicationVersion"] == 2 and hist[0]["isOutdated"] is False
    assert hist[1]["applicationVersion"] == 1 and hist[1]["isOutdated"] is True
