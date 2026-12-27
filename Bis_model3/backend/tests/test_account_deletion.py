import hashlib
import hmac
import json
import os
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

import main as main_module
from rag.conversation import ConversationStore
from registration_store import RegistrationStore
from security import create_access_token, hash_password
from whatsapp_linking import WhatsAppLinkStore


@pytest.fixture
def del_env(tmp_path, monkeypatch):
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
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-wa-secret")

    orig_users = dict(main_module.users_db)
    orig_apps = list(main_module.applications_db)
    orig_reqs = dict(main_module.requirements_db)
    orig_docs = list(main_module.documents_db)
    orig_acts = list(main_module.activities_db)
    orig_sessions = dict(main_module.sessions_db)
    orig_reset = dict(main_module.password_reset_tokens)

    u1_id = "usr-del-1"
    u2_id = "usr-del-2"
    main_module.users_db[u1_id] = {
        "id": u1_id,
        "fullName": "Delete Me",
        "email": "deleteme@example.com",
        "passwordHash": hash_password("DeletePass@2026"),
        "phone": "+919866600001",
        "userType": "Manufacturer",
        "organisation": "Delete Co",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    main_module.users_db[u2_id] = {
        "id": u2_id,
        "fullName": "Keep Me",
        "email": "keepme@example.com",
        "passwordHash": hash_password("KeepPass@2026"),
        "phone": "+919866600002",
        "userType": "Manufacturer",
        "organisation": "Keep Co",
    }

    wa_store.link_verified_user_atomic(u1_id, "+919866600001")
    wa_store.link_verified_user_atomic(u2_id, "+919866600002")

    app1_dir = os.path.join(upload_dir, "APP-DEL-1")
    app2_dir = os.path.join(upload_dir, "APP-DEL-2")
    os.makedirs(app1_dir, exist_ok=True)
    os.makedirs(app2_dir, exist_ok=True)
    f1 = os.path.join(app1_dir, "u1_doc.pdf")
    f2 = os.path.join(app2_dir, "u2_doc.pdf")
    with open(f1, "wb") as fp:
        fp.write(b"%PDF-1.4 user1")
    with open(f2, "wb") as fp:
        fp.write(b"%PDF-1.4 user2")

    main_module.applications_db.extend([
        {"id": "APP-DEL-1", "userId": u1_id, "productName": "U1 Bulb", "standardCode": "IS 16102"},
        {"id": "APP-DEL-2", "userId": u2_id, "productName": "U2 Helmet", "standardCode": "IS 4151"},
    ])
    main_module.requirements_db["APP-DEL-1"] = [{"id": "r1", "title": "Spec"}]
    main_module.requirements_db["APP-DEL-2"] = [{"id": "r2", "title": "Spec"}]
    main_module.documents_db.extend([
        {"id": "doc-del-1", "userId": u1_id, "applicationId": "APP-DEL-1", "storagePath": f1},
        {"id": "doc-del-2", "userId": u2_id, "applicationId": "APP-DEL-2", "storagePath": f2},
    ])
    main_module.activities_db.extend([
        {"id": "act-del-1", "userId": u1_id, "applicationId": "APP-DEL-1", "title": "U1"},
        {"id": "act-del-2", "userId": u2_id, "applicationId": "APP-DEL-2", "title": "U2"},
    ])
    main_module.password_reset_tokens["tok-u1"] = {"userId": u1_id, "email": "deleteme@example.com"}
    main_module.password_reset_tokens["tok-u2"] = {"userId": u2_id, "email": "keepme@example.com"}

    conv_store.get_or_create("conv-u1", user_id=u1_id, channel="web")
    conv_store.get_or_create("conv-u2", user_id=u2_id, channel="web")

    tok1, sid1 = create_access_token(u1_id)
    tok2, sid2 = create_access_token(u2_id)
    main_module.sessions_db[sid1] = u1_id
    main_module.sessions_db[sid2] = u2_id

    yield {
        "client": TestClient(main_module.app),
        "reg_store": reg_store,
        "wa_store": wa_store,
        "conv_store": conv_store,
        "reg_db": reg_db,
        "u1_id": u1_id,
        "u2_id": u2_id,
        "h1": {"Authorization": f"Bearer {tok1}"},
        "h2": {"Authorization": f"Bearer {tok2}"},
        "f1": f1,
        "f2": f2,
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
    main_module.password_reset_tokens.clear()
    main_module.password_reset_tokens.update(orig_reset)


def test_delete_account_validation_and_auth(del_env):
    client = del_env["client"]
    # Unauthenticated
    assert client.request("DELETE", "/api/auth/account", json={"password": "DeletePass@2026", "confirmation": "DELETE"}).status_code == 401
    # Missing/wrong confirmation
    assert client.request("DELETE", "/api/auth/account", json={"password": "DeletePass@2026", "confirmation": "NO"}, headers=del_env["h1"]).status_code == 400
    # Incorrect password
    assert client.request("DELETE", "/api/auth/account", json={"password": "WrongPassword", "confirmation": "DELETE"}, headers=del_env["h1"]).status_code == 401
    # User 1 still intact
    assert del_env["u1_id"] in main_module.users_db


def test_successful_account_deletion_isolation_and_revocation(del_env):
    client = del_env["client"]
    rag_chunks_before = len(main_module.rag_engine.index.chunks)

    # Even if payload tries to pass userId=u2_id, only authenticated u1_id is deleted
    r_del = client.request(
        "DELETE",
        "/api/auth/account",
        json={"password": "DeletePass@2026", "confirmation": "DELETE", "userId": del_env["u2_id"]},
        headers=del_env["h1"],
    )
    assert r_del.status_code == 200
    assert r_del.json()["status"] == "deleted"

    # 1. User 1, apps, requirements, docs, physical file, activities, reset tokens, conversations removed
    assert del_env["u1_id"] not in main_module.users_db
    assert not any(a.get("userId") == del_env["u1_id"] for a in main_module.applications_db)
    assert "APP-DEL-1" not in main_module.requirements_db
    assert not any(d.get("userId") == del_env["u1_id"] for d in main_module.documents_db)
    assert not os.path.exists(del_env["f1"])
    assert "tok-u1" not in main_module.password_reset_tokens
    assert del_env["conv_store"].get("conv-u1") is None

    # 2. Session & duplicate deletion & login rejected
    assert client.get("/api/auth/me", headers=del_env["h1"]).status_code == 401
    assert client.request("DELETE", "/api/auth/account", json={"password": "DeletePass@2026", "confirmation": "DELETE"}, headers=del_env["h1"]).status_code == 401
    assert client.post("/api/auth/login", json={"email": "deleteme@example.com", "password": "DeletePass@2026"}).status_code == 401

    # 3. WhatsApp unlinked & webhook rejects private queries
    assert del_env["wa_store"].get_active_link_by_phone("+919866600001") is None
    wh = {
        "object": "whatsapp_business_account",
        "entry": [{"id": "B1", "changes": [{"field": "messages", "value": {"messages": [{"from": "919866600001", "id": f"wamid.{uuid.uuid4().hex}", "timestamp": "1741500000", "text": {"body": "What is my application status?"}, "type": "text"}]}}]}],
    }
    raw = json.dumps(wh).encode("utf-8")
    sig = "sha256=" + hmac.new(b"test-wa-secret", raw, hashlib.sha256).hexdigest()
    r_wh = client.post("/api/webhook/whatsapp", content=raw, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    assert r_wh.status_code == 200
    assert r_wh.json()["status"] == "rejected_unlinked"

    # 4. Deletion journal anonymised & completed
    conn = sqlite3.connect(del_env["reg_db"])
    row = conn.execute("SELECT status, email, phone_number FROM account_deletions WHERE user_id = ?", (del_env["u1_id"],)).fetchone()
    conn.close()
    assert row == ("completed", None, None)

    # 5. User 2 (legacy) and shared BIS RAG chunks completely preserved
    assert del_env["u2_id"] in main_module.users_db
    assert os.path.exists(del_env["f2"])
    assert del_env["wa_store"].get_active_link_by_phone("+919866600002") is not None
    assert del_env["conv_store"].get("conv-u2") is not None
    assert "tok-u2" in main_module.password_reset_tokens
    assert client.get("/api/auth/me", headers=del_env["h2"]).status_code == 200
    assert len(main_module.rag_engine.index.chunks) == rag_chunks_before

    # Legacy User 2 can also delete their own account cleanly
    assert client.request("DELETE", "/api/auth/account", json={"password": "KeepPass@2026", "confirmation": "DELETE"}, headers=del_env["h2"]).status_code == 200
    assert del_env["u2_id"] not in main_module.users_db


def test_interrupted_deletion_recovery_after_restart(del_env):
    # Simulate process crash right after begin_account_deletion + tombstone
    del_id = del_env["reg_store"].begin_account_deletion(del_env["u1_id"], "deleteme@example.com", "+919866600001")
    main_module.users_db[del_env["u1_id"]]["accountStatus"] = "deleting"

    # Tombstoned user cannot access /api/auth/me or login even before recovery completes
    assert del_env["client"].get("/api/auth/me", headers=del_env["h1"]).status_code == 401
    assert del_env["client"].post("/api/auth/login", json={"email": "deleteme@example.com", "password": "DeletePass@2026"}).status_code == 401

    # Simulated container startup recovery
    recovered = main_module.recover_interrupted_deletions()
    assert recovered >= 1
    assert del_env["u1_id"] not in main_module.users_db
    assert del_env["wa_store"].get_active_link_by_phone("+919866600001") is None
    assert not os.path.exists(del_env["f1"])
    # Idempotent repeated recovery
    assert main_module.recover_interrupted_deletions() == 0


def test_backup_restoration_cannot_reactivate_deleted_account(del_env):
    from datetime import datetime, timedelta, timezone

    client = del_env["client"]
    u1_id = del_env["u1_id"]

    # Delete User 1
    assert client.request("DELETE", "/api/auth/account", json={"password": "DeletePass@2026", "confirmation": "DELETE"}, headers=del_env["h1"]).status_code == 200
    assert del_env["reg_store"].is_user_deleted(u1_id) is True

    # Simulate restoring an old backup of isense_db.json, password_reset_tokens, and whatsapp_links
    main_module.users_db[u1_id] = {
        "id": u1_id,
        "fullName": "Restored From Backup",
        "email": "deleteme@example.com",
        "passwordHash": hash_password("DeletePass@2026"),
        "phone": "+919866600001",
        "userType": "Manufacturer",
        "organisation": "Delete Co",
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
    }
    tok_restored, sid_restored = create_access_token(u1_id)
    main_module.sessions_db[sid_restored] = u1_id
    raw_reset = "restored-reset-token-123"
    reset_hash = hashlib.sha256(raw_reset.encode("utf-8")).hexdigest()
    main_module.password_reset_tokens[reset_hash] = {
        "userId": u1_id,
        "email": "deleteme@example.com",
        "expiresAt": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(),
    }
    del_env["wa_store"].link_verified_user_atomic(u1_id, "+919866600001")

    # Even before startup recovery runs, tombstone blocks JWT, login, reset-password, and WhatsApp webhook
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok_restored}"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "deleteme@example.com", "password": "DeletePass@2026"}).status_code == 401
    assert client.post("/api/auth/reset-password", json={"token": raw_reset, "newPassword": "NewPassword@2026"}).status_code == 400

    wh = {
        "object": "whatsapp_business_account",
        "entry": [{"id": "B1", "changes": [{"field": "messages", "value": {"messages": [{"from": "919866600001", "id": f"wamid.{uuid.uuid4().hex}", "timestamp": "1741500000", "text": {"body": "my application"}, "type": "text"}]}}]}],
    }
    raw = json.dumps(wh).encode("utf-8")
    sig = "sha256=" + hmac.new(b"test-wa-secret", raw, hashlib.sha256).hexdigest()
    r_wh = client.post("/api/webhook/whatsapp", content=raw, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    assert r_wh.status_code == 200
    assert r_wh.json()["status"] == "rejected_unlinked"

    # Startup recovery purges the restored backup records
    assert main_module.recover_interrupted_deletions() >= 1
    assert u1_id not in main_module.users_db
    assert del_env["wa_store"].get_active_link_by_phone("+919866600001") is None


def test_failure_resilience_json_sqlite_and_file_errors(del_env, monkeypatch):
    client = del_env["client"]

    # 1. File deletion failure & SQLite cleanup error do not leave account active
    monkeypatch.setattr(main_module, "_delete_app_upload_files", lambda *a, **kw: (_ for _ in ()).throw(PermissionError("Locked")))
    monkeypatch.setattr(del_env["wa_store"], "delete_user_data", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("SQLite busy")))
    r_ok = client.request("DELETE", "/api/auth/account", json={"password": "DeletePass@2026", "confirmation": "DELETE"}, headers=del_env["h1"])
    assert r_ok.status_code == 200
    assert del_env["u1_id"] not in main_module.users_db
    assert client.get("/api/auth/me", headers=del_env["h1"]).status_code == 401

    # 2. JSON persistence failure on User 2 leaves account tombstoned & inaccessible
    monkeypatch.setattr(main_module, "save_state_strict", lambda: (_ for _ in ()).throw(OSError("Disk error")))
    r_fail = client.request("DELETE", "/api/auth/account", json={"password": "KeepPass@2026", "confirmation": "DELETE"}, headers=del_env["h2"])
    assert r_fail.status_code == 500
    assert client.get("/api/auth/me", headers=del_env["h2"]).status_code == 401
    assert client.post("/api/auth/login", json={"email": "keepme@example.com", "password": "KeepPass@2026"}).status_code == 401
