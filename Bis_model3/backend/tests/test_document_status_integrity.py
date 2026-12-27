import os
import uuid
import pytest
from fastapi.testclient import TestClient

import main
from security import create_access_token


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    uploads_dir = tmp_path / "applicant_uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "APPLICANT_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setattr(main, "save_state", lambda: None)

    orig_apps = list(main.applications_db)
    orig_docs = list(main.documents_db)
    orig_reqs = {k: list(v) for k, v in main.requirements_db.items()}
    orig_users = dict(main.users_db)
    orig_sessions = dict(main.sessions_db)

    u1_id = f"usr-int-1-{uuid.uuid4().hex[:6]}"
    u2_id = f"usr-int-2-{uuid.uuid4().hex[:6]}"
    main.users_db[u1_id] = {
        "id": u1_id,
        "fullName": "User One",
        "email": f"{u1_id}@example.com",
        "userType": "Manufacturer",
        "organisation": "Org One",
    }
    main.users_db[u2_id] = {
        "id": u2_id,
        "fullName": "User Two",
        "email": f"{u2_id}@example.com",
        "userType": "Manufacturer",
        "organisation": "Org Two",
    }
    t1, s1 = create_access_token(u1_id)
    t2, s2 = create_access_token(u2_id)
    main.sessions_db[s1] = u1_id
    main.sessions_db[s2] = u2_id

    yield {
        "client": TestClient(main.app),
        "h1": {"Authorization": f"Bearer {t1}"},
        "h2": {"Authorization": f"Bearer {t2}"},
        "uploads_dir": uploads_dir,
    }

    main.applications_db[:] = orig_apps
    main.documents_db[:] = orig_docs
    main.requirements_db.clear()
    main.requirements_db.update(orig_reqs)
    main.users_db.clear()
    main.users_db.update(orig_users)
    main.sessions_db.clear()
    main.sessions_db.update(orig_sessions)


def _create_app(client, headers, name="LED Bulb 9W"):
    r = client.post(
        "/api/applications",
        headers=headers,
        json={
            "productName": name,
            "productCategory": "Lighting",
            "manufacturer": "Org One",
            "countryOfOrigin": "India",
            "description": "Test product",
        },
    )
    assert r.status_code == 200
    return r.json()


def test_1_and_2_new_application_starts_not_uploaded(isolated_env):
    client, h1 = isolated_env["client"], isolated_env["h1"]
    app = _create_app(client, h1)
    assert app["progress"] == 0
    assert app["completedDocuments"] == 0
    assert app["requirementsCount"]["completed"] == 0

    reqs = client.get(f"/api/applications/{app['id']}/requirements", headers=h1).json()
    assert len(reqs) >= 2
    titles = [r["title"] for r in reqs]
    assert "Product Technical Data Sheet" in titles
    assert "Manufacturer Incorporation & License" in titles
    for req in reqs:
        assert req["documentStatus"] == "NOT UPLOADED"
        assert req["status"] == "pending"
        assert req.get("fileName") is None


def test_3_4_5_6_9_10_upload_verify_replace_delete_refresh_and_missing_file(isolated_env):
    client, h1 = isolated_env["client"], isolated_env["h1"]
    app = _create_app(client, h1)
    app_id = app["id"]
    reqs = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
    target_req = reqs[0]

    # Reject forging completed without verified document
    forge = client.patch(
        f"/api/applications/{app_id}/requirements/{target_req['id']}?status=completed",
        headers=h1,
    )
    assert forge.status_code == 400

    # 3. Upload valid file -> UPLOADED (not VERIFIED)
    up = client.post(
        "/api/documents/upload",
        headers=h1,
        data={"applicationId": app_id, "category": target_req["title"], "requirementId": target_req["id"]},
        files={"file": ("datasheet_v1.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF", "application/pdf")},
    )
    assert up.status_code == 200
    doc1 = up.json()

    reqs_after_upload = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
    r_up = next(r for r in reqs_after_upload if r["id"] == target_req["id"])
    assert r_up["documentStatus"] == "UPLOADED"
    assert r_up["verificationStatus"] == "PENDING VERIFICATION"
    assert r_up["fileName"] == "datasheet_v1.pdf"
    assert r_up["status"] == "in_progress"

    # 4. Manufacturer self-verification blocked (403); authorised reviewer verifies -> VERIFIED
    assert client.patch(f"/api/documents/{doc1['id']}", headers=h1, json={"status": "Verified"}).status_code == 403
    from security import create_access_token
    import main as main_module
    rev_id = "usr-doc-rev-1"
    main_module.users_db[rev_id] = {"id": rev_id, "fullName": "Rev", "email": "rev-doc@example.com", "role": "reviewer", "userType": "Reviewer"}
    rev_tok, rev_sid = create_access_token(rev_id)
    main_module.sessions_db[rev_sid] = rev_id
    ver = client.patch(f"/api/documents/{doc1['id']}", headers={"Authorization": f"Bearer {rev_tok}"}, json={"status": "Verified"})
    assert ver.status_code == 200
    reqs_ver = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
    r_ver = next(r for r in reqs_ver if r["id"] == target_req["id"])
    assert r_ver["documentStatus"] == "VERIFIED"
    assert r_ver["status"] == "completed"

    # 10. Missing storage file on disk -> must not stay VERIFIED/completed
    os.remove(doc1["filePath"])
    reqs_missing = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
    r_missing = next(r for r in reqs_missing if r["id"] == target_req["id"])
    assert r_missing["documentStatus"] == "NOT UPLOADED"
    assert r_missing["status"] == "pending"

    # 6. Replace document -> reflects new file
    up2 = client.post(
        "/api/documents/upload",
        headers=h1,
        data={"applicationId": app_id, "category": target_req["title"], "requirementId": target_req["id"]},
        files={"file": ("datasheet_v2.pdf", b"%PDF-1.4\n1 0 obj\n<< /Length 2 >>\nendobj\n%%EOF", "application/pdf")},
    )
    assert up2.status_code == 200
    doc2 = up2.json()
    reqs_rep = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
    r_rep = next(r for r in reqs_rep if r["id"] == target_req["id"])
    assert r_rep["documentStatus"] == "UPLOADED"
    assert r_rep["fileName"] == "datasheet_v2.pdf"

    # 5 & 9. Delete document & refresh -> returns to NOT UPLOADED
    dele = client.delete(f"/api/documents/{doc2['id']}", headers=h1)
    assert dele.status_code == 200
    reqs_del = client.get(f"/api/applications/{app_id}/requirements", headers=h1).json()
    r_del = next(r for r in reqs_del if r["id"] == target_req["id"])
    assert r_del["documentStatus"] == "NOT UPLOADED"
    assert r_del["fileName"] is None


def test_7_and_8_application_and_user_isolation(isolated_env):
    client, h1, h2 = isolated_env["client"], isolated_env["h1"], isolated_env["h2"]
    app1 = _create_app(client, h1, "LED Bulb A")
    app2 = _create_app(client, h1, "LED Bulb B")

    reqs1 = client.get(f"/api/applications/{app1['id']}/requirements", headers=h1).json()
    client.post(
        "/api/documents/upload",
        headers=h1,
        data={"applicationId": app1["id"], "category": reqs1[0]["title"], "requirementId": reqs1[0]["id"]},
        files={"file": ("app1_only.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF", "application/pdf")},
    )

    # 7. Different application stays NOT UPLOADED
    reqs2 = client.get(f"/api/applications/{app2['id']}/requirements", headers=h1).json()
    assert all(r["documentStatus"] == "NOT UPLOADED" for r in reqs2)

    # 8. Different user cannot access app1's requirements
    other = client.get(f"/api/applications/{app1['id']}/requirements", headers=h2)
    assert other.status_code == 403
