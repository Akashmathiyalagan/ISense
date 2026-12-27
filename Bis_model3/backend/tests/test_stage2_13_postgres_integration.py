"""
ISense Stage 2.13: Real PostgreSQL Integration, RLS, Concurrency & Outage Tests.
Executed against a live PostgreSQL 16 instance (NO mocking of DB).
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

import main
from db.database import check_db_health, get_database_url, get_db, init_db_engine
from db.models import (
    AccountTombstone,
    Application,
    ApplicationDocument,
    ApplicationRequirement,
    AuditEvent,
    BusinessAuditEvent,
    LegalHold,
    ManufacturerFactory,
    MigrationQuarantine,
    Organisation,
    OrganisationMembership,
    PasswordResetToken,
    RagConversation,
    RagMessage,
    RegulatorySnapshot,
    ReviewerAssignment,
    SecurityAlert,
    SecurityEvent,
    SecurityNotification,
    User,
    UserSession,
)
from db.repository import PostgresRepository
from migrate_to_postgres import run_migration


pytestmark = pytest.mark.skipif(
    not get_database_url().startswith("postgresql"),
    reason="PostgreSQL DATABASE_URL not configured",
)

EXPECTED_47_TABLES = {
    "organisations",
    "organisation_memberships",
    "users",
    "manufacturer_profiles",
    "manufacturer_factories",
    "authorised_representatives",
    "user_sessions",
    "password_reset_tokens",
    "rate_limit_events",
    "pending_registrations",
    "otp_challenges",
    "account_tombstones",
    "whatsapp_links",
    "whatsapp_otp_challenges",
    "whatsapp_questionnaire_sessions",
    "support_tickets",
    "consent_policies",
    "consent_events",
    "legal_holds",
    "legal_hold_history",
    "applications",
    "application_requirements",
    "application_documents",
    "document_versions",
    "document_analysis_results",
    "document_validation_history",
    "application_activities",
    "application_revisions",
    "application_ai_research_history",
    "reviewer_assignments",
    "regulatory_schemes",
    "regulatory_sources",
    "regulatory_source_versions",
    "regulatory_snapshots",
    "regulatory_evaluation_history",
    "rag_conversations",
    "rag_messages",
    "audit_actor_labels",
    "audit_events",
    "business_audit_events",
    "security_events",
    "audit_chain_checkpoints",
    "audit_archived_segments",
    "security_alerts",
    "security_alert_history",
    "security_notifications",
    "migration_quarantine",
}


def _seed_org_and_user(s, *, prefix: str, role: str = "manufacturer", member_role: str = "OWNER"):
    suffix = uuid.uuid4().hex[:6]
    uid = f"{prefix}-u-{suffix}"
    org_id = f"org-{uid}"
    u = User(
        id=uid,
        full_name=f"User {prefix}",
        email=f"{uid}@example.com",
        password_hash="h",
        role=role,
        organisation=f"Org {prefix}",
    )
    o = Organisation(id=org_id, name=f"Org {prefix}")
    s.add_all([u, o])
    s.flush()
    m = OrganisationMembership(
        id=f"mem-{uid}",
        organisation_id=org_id,
        user_id=uid,
        member_role=member_role,
        status="active",
    )
    s.add(m)
    s.flush()
    return uid, org_id


def _cleanup_org_and_user(s, uid: str, org_id: str) -> None:
    s.execute(text("DELETE FROM organisation_memberships WHERE user_id = :uid OR organisation_id = :oid"), {"uid": uid, "oid": org_id})
    s.execute(text("DELETE FROM user_sessions WHERE user_id = :uid"), {"uid": uid})
    s.execute(text("DELETE FROM password_reset_tokens WHERE user_id = :uid"), {"uid": uid})
    s.execute(text("DELETE FROM organisations WHERE id = :oid"), {"oid": org_id})
    s.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})


@pytest.fixture(scope="module", autouse=True)
def pg_schema_ready():
    eng = init_db_engine()
    assert eng is not None
    yield


def test_alembic_head_47_tables_rls_and_composite_tenant_fks():
    h = check_db_health()
    assert h["configured"] is True and h["connected"] is True

    with get_db() as s:
        ver = s.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert ver == "0006_multichannel_notifications"

        tables = set(
            s.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            ).scalars().all()
        )
        assert EXPECTED_47_TABLES.issubset(tables)

        role_row = s.execute(
            text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'isense_app'")
        ).one()
        assert role_row[0] == "isense_app"
        assert role_row[1] is False
        assert role_row[2] is False

        force_rls_tables = set(
            s.execute(
                text(
                    "SELECT relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relforcerowsecurity = true"
                )
            ).scalars().all()
        )
        assert EXPECTED_47_TABLES.issubset(force_rls_tables)

    # Composite tenant FKs & ON DELETE RESTRICT
    uid_a, org_a = None, None
    uid_b, org_b = None, None
    fac_b = f"fac-b-{uuid.uuid4().hex[:6]}"
    app_a = f"APP-A-{uuid.uuid4().hex[:6]}"
    app_b = f"APP-B-{uuid.uuid4().hex[:6]}"
    req_b = f"req-b-{uuid.uuid4().hex[:6]}"
    try:
        with get_db() as s:
            uid_a, org_a = _seed_org_and_user(s, prefix="fk-a")
            uid_b, org_b = _seed_org_and_user(s, prefix="fk-b")
            s.add(ManufacturerFactory(id=fac_b, organisation_id=org_b, factory_name="Factory B"))
            s.flush()
            s.add(Application(id=app_a, organisation_id=org_a, created_by_user_id=uid_a, user_id=uid_a, product_name="Prod A"))
            s.add(Application(id=app_b, organisation_id=org_b, created_by_user_id=uid_b, user_id=uid_b, product_name="Prod B"))
            s.flush()
            s.add(ApplicationRequirement(id=req_b, application_id=app_b, organisation_id=org_b, title="Req B"))

        # Cross-org factory attachment rejected by fk_apps_org_factory (organisation_id, factory_id)
        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.add(Application(
                    id=f"APP-XORG-{uuid.uuid4().hex[:6]}",
                    organisation_id=org_a,
                    created_by_user_id=uid_a,
                    user_id=uid_a,
                    factory_id=fac_b,
                    product_name="Cross Org Factory",
                ))

        # Cross-org requirement attachment rejected by fk_reqs_org_app (organisation_id, application_id)
        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.add(ApplicationRequirement(
                    id=f"req-xorg-{uuid.uuid4().hex[:6]}",
                    application_id=app_b,
                    organisation_id=org_a,
                    title="Cross Org Req",
                ))

        # Cross-app requirement reference on document rejected by fk_docs_app_req (application_id, requirement_id)
        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.add(ApplicationDocument(
                    id=f"doc-xapp-{uuid.uuid4().hex[:6]}",
                    application_id=app_a,
                    organisation_id=org_a,
                    requirement_id=req_b,
                    file_name="x.pdf",
                ))

        # ON DELETE RESTRICT on organisation_memberships blocks deleting org/user directly
        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.execute(text("DELETE FROM organisations WHERE id = :oid"), {"oid": org_a})

        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid_a})

        # Rollback test leaves no partial state
        uid_rb = f"pg-rb-{uuid.uuid4().hex[:6]}"
        with pytest.raises(RuntimeError):
            with get_db() as s:
                s.add(User(id=uid_rb, full_name="RB", email=f"{uid_rb}@example.com", password_hash="h", role="manufacturer"))
                raise RuntimeError("Force rollback")
        with get_db() as s:
            assert s.get(User, uid_rb) is None
    finally:
        with get_db() as s:
            s.execute(text("DELETE FROM application_requirements WHERE id = :rid"), {"rid": req_b})
            s.execute(text("DELETE FROM applications WHERE id IN (:a, :b)"), {"a": app_a, "b": app_b})
            s.execute(text("DELETE FROM manufacturer_factories WHERE id = :fid"), {"fid": fac_b})
            if uid_a and org_a:
                _cleanup_org_and_user(s, uid_a, org_a)
            if uid_b and org_b:
                _cleanup_org_and_user(s, uid_b, org_b)


def test_negative_sql_rls_cross_tenant_and_fail_closed():
    uid_a, org_a = None, None
    uid_b, org_b = None, None
    app_a = f"APP-RLSA-{uuid.uuid4().hex[:6]}"
    app_b = f"APP-RLSB-{uuid.uuid4().hex[:6]}"
    req_b = f"req-rlsb-{uuid.uuid4().hex[:6]}"
    conv_b = f"conv-rlsb-{uuid.uuid4().hex[:6]}"
    msg_b = f"msg-rlsb-{uuid.uuid4().hex[:6]}"
    try:
        with get_db() as s:
            uid_a, org_a = _seed_org_and_user(s, prefix="rls-a")
            uid_b, org_b = _seed_org_and_user(s, prefix="rls-b")
            s.add(Application(id=app_a, organisation_id=org_a, created_by_user_id=uid_a, user_id=uid_a, product_name="RLS A"))
            s.add(Application(id=app_b, organisation_id=org_b, created_by_user_id=uid_b, user_id=uid_b, product_name="RLS B"))
            s.flush()
            s.add(ApplicationRequirement(id=req_b, application_id=app_b, organisation_id=org_b, title="Req B"))
            s.add(RagConversation(id=conv_b, user_id=uid_b, organisation_id=org_b, title="Conv B"))
            s.flush()
            s.add(RagMessage(id=msg_b, conversation_id=conv_b, user_id=uid_b, role="user", content="Secret B"))

        # 1. Missing context must fail-closed (0 rows) under isense_app
        with get_db() as s:
            s.execute(text("SET LOCAL ROLE isense_app"))
            PostgresRepository.set_rls_context_tx(s, user_id="", role="", org_id="")
            assert s.execute(text("SELECT count(*) FROM users")).scalar_one() == 0
            assert s.execute(text("SELECT count(*) FROM applications")).scalar_one() == 0
            assert s.execute(text("SELECT count(*) FROM rag_messages")).scalar_one() == 0
            assert s.execute(text("SELECT count(*) FROM audit_events")).scalar_one() == 0

        # 2. User A / Org A cannot see User B, Org B, App B, Req B, or RAG B
        with get_db() as s:
            s.execute(text("SET LOCAL ROLE isense_app"))
            PostgresRepository.set_rls_context_tx(s, user_id=uid_a, role="manufacturer", org_id=org_a)

            # User A sees only self
            visible_users = s.execute(text("SELECT id FROM users WHERE id IN (:a, :b)"), {"a": uid_a, "b": uid_b}).scalars().all()
            assert visible_users == [uid_a]

            # Org A sees only Org A & App A
            visible_orgs = s.execute(text("SELECT id FROM organisations WHERE id IN (:a, :b)"), {"a": org_a, "b": org_b}).scalars().all()
            assert visible_orgs == [org_a]
            visible_apps = s.execute(text("SELECT id FROM applications WHERE id IN (:a, :b)"), {"a": app_a, "b": app_b}).scalars().all()
            assert visible_apps == [app_a]

            # App A user cannot read App B requirement or RAG B message
            assert s.execute(text("SELECT id FROM application_requirements WHERE id = :rid"), {"rid": req_b}).scalars().all() == []
            assert s.execute(text("SELECT id FROM rag_conversations WHERE id = :cid"), {"cid": conv_b}).scalars().all() == []
            assert s.execute(text("SELECT id FROM rag_messages WHERE id = :mid"), {"mid": msg_b}).scalars().all() == []

            # Manufacturer cannot read or delete audit_events or security_events
            assert s.execute(text("SELECT count(*) FROM audit_events")).scalar_one() == 0
            assert s.execute(text("SELECT count(*) FROM security_events")).scalar_one() == 0
            deleted = s.execute(text("DELETE FROM audit_events")).rowcount
            assert deleted == 0

            # Cross-tenant INSERT into App B's requirement is blocked by RLS WITH CHECK
            with pytest.raises(ProgrammingError):
                s.execute(
                    text(
                        "INSERT INTO application_requirements (id, application_id, organisation_id, title, status, required, uploaded) "
                        "VALUES (:id, :aid, :oid, 'Intrusion', 'pending', true, false)"
                    ),
                    {"id": f"req-intr-{uuid.uuid4().hex[:6]}", "aid": app_b, "oid": org_b},
                )

        # 3. isense_app cannot bypass RLS even if it sets row_security = off (rolbypassrls is false)
        with get_db() as s:
            s.execute(text("SET LOCAL ROLE isense_app"))
            PostgresRepository.set_rls_context_tx(s, user_id=uid_a, role="manufacturer", org_id=org_a)
            s.execute(text("SET LOCAL row_security = off"))
            with pytest.raises(ProgrammingError, match="row-level security"):
                s.execute(text("SELECT count(*) FROM applications WHERE id = :aid"), {"aid": app_b})
    finally:
        with get_db() as s:
            s.execute(text("DELETE FROM rag_messages WHERE id = :mid"), {"mid": msg_b})
            s.execute(text("DELETE FROM rag_conversations WHERE id = :cid"), {"cid": conv_b})
            s.execute(text("DELETE FROM application_requirements WHERE id = :rid"), {"rid": req_b})
            s.execute(text("DELETE FROM applications WHERE id IN (:a, :b)"), {"a": app_a, "b": app_b})
            if uid_a and org_a:
                _cleanup_org_and_user(s, uid_a, org_a)
            if uid_b and org_b:
                _cleanup_org_and_user(s, uid_b, org_b)


def test_pg_suspend_tombstone_role_change_and_reviewer_reassignment():
    mfg_id, org_mfg = None, None
    rev1_id, org_r1 = None, None
    rev2_id, org_r2 = None, None
    adm_id, org_adm = None, None
    app_id = f"APP-PG-{uuid.uuid4().hex[:6]}"
    asg_id = f"asg-pg-{uuid.uuid4().hex[:6]}"
    try:
        with get_db() as s:
            mfg_id, org_mfg = _seed_org_and_user(s, prefix="mfg", role="manufacturer")
            rev1_id, org_r1 = _seed_org_and_user(s, prefix="r1", role="reviewer")
            rev2_id, org_r2 = _seed_org_and_user(s, prefix="r2", role="reviewer")
            adm_id, org_adm = _seed_org_and_user(s, prefix="adm", role="admin")
            s.add(UserSession(jti=f"jti-{mfg_id}", user_id=mfg_id, revoked=False))
            s.add(Application(id=app_id, organisation_id=org_mfg, created_by_user_id=mfg_id, user_id=mfg_id, product_name="PG Switchgear"))
            s.flush()
            s.add(ReviewerAssignment(id=asg_id, reviewer_id=rev1_id, application_id=app_id, assigned_by=adm_id, status="active"))

        with get_db() as s:
            u, rev_cnt = PostgresRepository.suspend_user_tx(s, user_id=mfg_id, actor_id=adm_id, actor_role="admin", reason="PG QA suspend")
            assert u.account_status == "suspended" and rev_cnt == 1

        with get_db() as s:
            new_asg = PostgresRepository.reassign_reviewer_tx(s, assignment_id=asg_id, new_reviewer_id=rev2_id, actor_id=adm_id, actor_role="admin")
            assert new_asg.reviewer_id == rev2_id
            assert s.get(ReviewerAssignment, asg_id).status == "reassigned"

        with get_db() as s:
            s.add(UserSession(jti=f"jti-r-{rev1_id}", user_id=rev1_id, revoked=False))
        with get_db() as s:
            u_r, r_cnt = PostgresRepository.change_role_tx(
                s, user_id=rev1_id, new_role="admin", new_user_type="Admin", actor_id=adm_id, actor_role="super_admin", reason="Promote in PG"
            )
            assert u_r.role == "admin" and r_cnt == 1

        with get_db() as s:
            s.add(AccountTombstone(user_id=mfg_id, deletion_id=f"del-{uuid.uuid4().hex[:6]}", status="completed", started_at="2026-12-26T00:00:00Z"))
        with pytest.raises(ValueError, match="TOMBSTONED"):
            with get_db() as s:
                PostgresRepository.reactivate_user_tx(s, user_id=mfg_id, actor_id=adm_id, actor_role="admin", reason="Blocked")
    finally:
        with get_db() as s:
            s.execute(text("DELETE FROM reviewer_assignments WHERE application_id = :aid"), {"aid": app_id})
            s.execute(text("DELETE FROM applications WHERE id = :aid"), {"aid": app_id})
            if mfg_id:
                s.execute(text("DELETE FROM account_tombstones WHERE user_id = :uid"), {"uid": mfg_id})
            for u, o in ((mfg_id, org_mfg), (rev1_id, org_r1), (rev2_id, org_r2), (adm_id, org_adm)):
                if u and o:
                    _cleanup_org_and_user(s, u, o)


def test_pg_concurrent_optimistic_locking_and_snapshot_preservation():
    uid, org_id = None, None
    app_id = f"APP-CONC-{uuid.uuid4().hex[:6]}"
    try:
        with get_db() as s:
            uid, org_id = _seed_org_and_user(s, prefix="conc")
            s.add(Application(id=app_id, organisation_id=org_id, created_by_user_id=uid, user_id=uid, product_name="Conc Device", version=1))
            s.flush()
            s.add(RegulatorySnapshot(
                snapshot_id=f"snap-1-{uuid.uuid4().hex[:6]}",
                application_id=app_id, organisation_id=org_id,
                standard_code="IS 13252", standard_title="IT Safety",
                certification_scheme="Scheme II / CRS", scheme_id="scheme_ii_crs", scheme_version=1,
                air_status="NOT_APPLICABLE_DOMESTIC",
            ))

        def _attempt_update(new_name: str) -> str:
            try:
                with get_db() as s:
                    PostgresRepository.update_application_optimistic_tx(
                        s, app_id=app_id, expected_version=1, updates={"product_name": new_name}, actor_id=uid, actor_role="manufacturer"
                    )
                return "OK"
            except ValueError as exc:
                return str(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(_attempt_update, ["Name A", "Name B"]))
        assert results.count("OK") == 1
        assert results.count("VERSION_CONFLICT") == 1

        with get_db() as s:
            snap2 = PostgresRepository.re_evaluate_application_tx(
                s, app_id=app_id, standard_code="IS 13252", standard_title="IT Safety",
                certification_scheme="Scheme II / CRS", scheme_id="scheme_ii_crs", scheme_version=2,
                air_status="NOT_APPLICABLE_DOMESTIC", source_versions={}, checklist_titles=["Data Sheet"],
                actor_id=uid, actor_role="admin", reason="PG re-eval",
            )
            assert snap2.previous_snapshot_id is not None
            snaps = s.execute(select(RegulatorySnapshot).where(RegulatorySnapshot.application_id == app_id)).scalars().all()
            assert len(snaps) == 2
    finally:
        with get_db() as s:
            s.execute(text("DELETE FROM regulatory_evaluation_history WHERE application_id = :aid"), {"aid": app_id})
            s.execute(text("DELETE FROM regulatory_snapshots WHERE application_id = :aid"), {"aid": app_id})
            s.execute(text("DELETE FROM applications WHERE id = :aid"), {"aid": app_id})
            if uid and org_id:
                _cleanup_org_and_user(s, uid, org_id)


def test_concurrent_3_chain_audit_writes_rollback_and_tamper_detection():
    created_audit_ids = []
    created_biz_ids = []
    created_sec_ids = []
    try:
        # Empty-chain safety check (never raises even if a chain has 0 rows)
        with get_db() as s:
            for cat in ("AUDIT", "BUSINESS", "SECURITY"):
                res = PostgresRepository.verify_hash_chain(s, cat)
                assert res["valid"] is True

        # Concurrent writes across all 3 chains (advisory locks 1001, 1002, 1003)
        def _write_chain(idx: int):
            with get_db() as s:
                aid = PostgresRepository.record_audit_store_event_tx(
                    s, actor_id=f"actor-{idx}", actor_role="system", category="AUDIT",
                    action="CONCURRENT_AUDIT", target_type="test", target_id=f"t-{idx}",
                )
                bid = PostgresRepository.record_audit_event_tx(
                    s, event_category="BUSINESS", event_type="TEST_BIZ",
                    actor_id=f"actor-{idx}", actor_role="admin", target_type="application",
                    target_id=f"app-{idx}", action="CONCURRENT_BIZ",
                )
                sid = PostgresRepository.record_audit_event_tx(
                    s, event_category="SECURITY", event_type="TEST_SEC",
                    actor_id=f"actor-{idx}", actor_role="security_admin", target_type="user",
                    target_id=f"u-{idx}", action="CONCURRENT_SEC",
                )
                return aid, bid, sid

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for aid, bid, sid in pool.map(_write_chain, range(6)):
                created_audit_ids.append(aid)
                created_biz_ids.append(bid)
                created_sec_ids.append(sid)

        with get_db() as s:
            assert PostgresRepository.verify_hash_chain(s, "AUDIT")["valid"] is True
            assert PostgresRepository.verify_hash_chain(s, "BUSINESS")["valid"] is True
            assert PostgresRepository.verify_hash_chain(s, "SECURITY")["valid"] is True

        # Rollback leaves chain intact
        rb_tag = f"rb-{uuid.uuid4().hex[:6]}"
        with pytest.raises(RuntimeError):
            with get_db() as s:
                PostgresRepository.record_audit_event_tx(
                    s, event_category="SECURITY", event_type="ROLLBACK_TEST",
                    actor_id="rb", actor_role="security_admin", target_type="user",
                    target_id=rb_tag, action="ROLLBACK_SEC",
                )
                raise RuntimeError("abort audit tx")
        with get_db() as s:
            assert s.execute(select(SecurityEvent).where(SecurityEvent.target_id == rb_tag)).scalar_one_or_none() is None
            assert PostgresRepository.verify_hash_chain(s, "SECURITY")["valid"] is True

        # Tamper detection: mutate a row's action and confirm verify_hash_chain catches it
        target_eid = created_biz_ids[-1]
        with get_db() as s:
            row = s.execute(select(BusinessAuditEvent).where(BusinessAuditEvent.event_id == target_eid)).scalar_one()
            orig_action = row.action
            target_seq = row.seq
            row.action = "TAMPERED_ACTION"
        with get_db() as s:
            tampered = PostgresRepository.verify_hash_chain(s, "BUSINESS")
            assert tampered["valid"] is False
            assert tampered["brokenAtSeq"] == target_seq
        with get_db() as s:
            row = s.execute(select(BusinessAuditEvent).where(BusinessAuditEvent.event_id == target_eid)).scalar_one()
            row.action = orig_action
    finally:
        with get_db() as s:
            if created_audit_ids:
                s.execute(text("DELETE FROM audit_events WHERE id = ANY(:ids)"), {"ids": created_audit_ids})
            if created_biz_ids:
                s.execute(text("DELETE FROM business_audit_events WHERE event_id = ANY(:ids)"), {"ids": created_biz_ids})
            if created_sec_ids:
                s.execute(text("DELETE FROM security_events WHERE event_id = ANY(:ids)"), {"ids": created_sec_ids})


def test_atomic_password_reset_outbox_lease_recovery_and_legal_hold():
    uid, org_id = None, None
    alert_id = f"alt-pg-{uuid.uuid4().hex[:6]}"
    hold_id = f"lh-pg-{uuid.uuid4().hex[:6]}"
    tok_hash = hashlib.sha256(f"raw-{uuid.uuid4().hex}".encode()).hexdigest()
    exp_hash = hashlib.sha256(f"exp-{uuid.uuid4().hex}".encode()).hexdigest()
    try:
        with get_db() as s:
            uid, org_id = _seed_org_and_user(s, prefix="rst")
            PostgresRepository.create_password_reset_token_tx(
                s, token_hash=tok_hash, user_id=uid, expires_at=datetime.now(timezone.utc) + timedelta(minutes=15)
            )
            s.add(PasswordResetToken(
                token_hash=exp_hash, user_id=uid,
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
                consumed_at=None,
            ))

        # Concurrent replay protection: only 1 of 4 callers can consume tok_hash
        def _consume(_):
            with get_db() as s:
                return PostgresRepository.consume_password_reset_token_tx(s, token_hash=tok_hash)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            res = list(pool.map(_consume, range(4)))
        assert res.count(uid) == 1
        assert res.count(None) == 3

        # Expired token cannot be consumed
        with get_db() as s:
            assert PostgresRepository.consume_password_reset_token_tx(s, token_hash=exp_hash) is None

        # Outbox enqueue -> claim -> expired lease recovery
        with get_db() as s:
            s.add(SecurityAlert(
                id=alert_id, alert_type="cross_tenant_attempt", title="PG Outbox", severity="HIGH",
                actor_id=uid, created_at="2026-12-26T00:00:00Z", created_epoch=time.time(), status="OPEN", version=1,
            ))
            s.flush()
            ntf = PostgresRepository.enqueue_security_notification_tx(
                s, alert_id=alert_id, recipient="secops@example.com", max_attempts=3
            )
            ntf_id = ntf.id
            claimed = PostgresRepository.claim_security_notifications_tx(s, worker_id="w-1", batch_size=10, lease_seconds=60)
            assert any(c.id == ntf_id for c in claimed)
            # Force lease expiration in DB
            s.execute(
                text("UPDATE security_notifications SET lease_expires_at = NOW() - INTERVAL '5 minutes' WHERE id = :nid"),
                {"nid": ntf_id},
            )
            recovered = PostgresRepository.recover_expired_notification_leases_tx(s)
            assert recovered >= 1
            refreshed = s.get(SecurityNotification, ntf_id)
            assert refreshed.status == "RETRY_SCHEDULED"
            assert refreshed.locked_by is None

        # Legal hold typed FK blocks deletion + num_nonnulls=1 CHECK enforced
        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.add(LegalHold(
                    id=f"lh-bad-{uuid.uuid4().hex[:6]}",
                    target_type="user",
                    user_id=uid,
                    organisation_id=org_id,
                    reason="Invalid dual target",
                    placed_by="sec-admin",
                    created_at="2026-12-26T00:00:00Z",
                ))

        with get_db() as s:
            s.add(LegalHold(
                id=hold_id, target_type="user", user_id=uid,
                reason="Litigation hold", placed_by="sec-admin", created_at="2026-12-26T00:00:00Z",
            ))

        with pytest.raises(IntegrityError):
            with get_db() as s:
                s.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    finally:
        with get_db() as s:
            s.execute(text("DELETE FROM legal_holds WHERE id = :hid"), {"hid": hold_id})
            s.execute(text("DELETE FROM security_notifications WHERE alert_id = :aid"), {"aid": alert_id})
            s.execute(text("DELETE FROM security_alerts WHERE id = :aid"), {"aid": alert_id})
            if uid and org_id:
                _cleanup_org_and_user(s, uid, org_id)


def test_quarantine_idempotent_migration_and_503_outage():
    tmp_dir = tempfile.mkdtemp(prefix="pg_mig_test_")
    uid = f"mig-u-{uuid.uuid4().hex[:6]}"
    org_id = f"org-{uid}"
    app_id = f"APP-MIG-{uuid.uuid4().hex[:6]}"
    orphan_app_id = f"APP-ORPH-{uuid.uuid4().hex[:6]}"
    try:
        with open(os.path.join(tmp_dir, "isense_db.json"), "w", encoding="utf-8") as f:
            json.dump({
                "users": {uid: {"id": uid, "fullName": "Mig User", "email": f"{uid}@example.com", "passwordHash": "h", "role": "manufacturer"}},
                "applications": [
                    {"id": app_id, "userId": uid, "productName": "Mig Product", "status": "Documents Pending"},
                    {"id": orphan_app_id, "userId": "missing-user-xyz", "productName": "Orphan", "status": "Documents Pending"},
                ],
                "requirements": {}, "documents": [], "sessions": {}, "reviewerAssignments": [],
            }, f)

        res1 = run_migration(storage_dir=tmp_dir, database_url=get_database_url(), create_backup=True)
        assert res1["importedCounts"]["users"] == 1
        assert res1["importedCounts"]["applications"] == 1
        assert res1["quarantinedCounts"]["applications"] >= 1
        assert os.path.isdir(res1["backupPath"])

        with get_db() as s:
            q_rows = s.execute(
                select(MigrationQuarantine).where(MigrationQuarantine.source_record_id == orphan_app_id)
            ).scalars().all()
            assert len(q_rows) >= 1

        # Second run is idempotent
        res2 = run_migration(storage_dir=tmp_dir, database_url=get_database_url(), create_backup=False)
        assert res2["importedCounts"]["users"] == 0 and res2["skippedCounts"]["users"] == 1
        assert res2["importedCounts"]["applications"] == 0 and res2["skippedCounts"]["applications"] == 1

        # Outage behaviour: save_state_strict & FastAPI handler return 503 CRITICAL_OPERATION_PERSISTENCE_FAILED
        main.users_db[uid] = {
            "id": uid,
            "fullName": "Mig User",
            "email": f"{uid}@example.com",
            "passwordHash": "h",
            "role": "manufacturer",
        }
        try:
            with patch("main.check_db_health", return_value={"configured": True, "connected": False, "latencyMs": None}):
                with pytest.raises(main.CriticalPersistenceError):
                    main.save_state_strict()

                with TestClient(main.app) as client:
                    resp = client.post("/api/auth/forgot-password", json={"email": f"{uid}@example.com"})
                    assert resp.status_code == 503
                    body = resp.json()
                    assert body["detail"]["code"] == "CRITICAL_OPERATION_PERSISTENCE_FAILED"
        finally:
            main.users_db.pop(uid, None)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        with get_db() as s:
            s.execute(text("DELETE FROM migration_quarantine WHERE source_record_id = :aid"), {"aid": orphan_app_id})
            s.execute(text("DELETE FROM applications WHERE id = :aid"), {"aid": app_id})
            _cleanup_org_and_user(s, uid, org_id)


def test_rag_composite_ownership_fk_and_rls():
    """Task 3: RagMessage cannot reference another user's RagConversation via composite FK fk_rag_msg_user_conv."""
    uid_a, org_a = None, None
    uid_b, org_b = None, None
    conv_b = f"conv-fk-b-{uuid.uuid4().hex[:6]}"
    try:
        with get_db() as s:
            uid_a, org_a = _seed_org_and_user(s, prefix="ragfk-a")
            uid_b, org_b = _seed_org_and_user(s, prefix="ragfk-b")
            s.add(RagConversation(id=conv_b, user_id=uid_b, organisation_id=org_b, title="B Private"))
            s.flush()

        # Cross-user RagMessage insert must fail composite FK fk_rag_msg_user_conv
        with pytest.raises(IntegrityError, match="fk_rag_msg_user_conv"):
            with get_db() as s:
                s.add(
                    RagMessage(
                        id=f"msg-cross-{uuid.uuid4().hex[:6]}",
                        conversation_id=conv_b,
                        user_id=uid_a,
                        role="user",
                        content="Cross-tenant hijack attempt",
                    )
                )

        # Under isense_app RLS, User A cannot see or insert into User B's conversation
        with get_db() as s:
            s.execute(text("SET LOCAL ROLE isense_app"))
            PostgresRepository.set_rls_context_tx(s, user_id=uid_a, role="manufacturer", org_id=org_a)
            assert s.execute(text("SELECT id FROM rag_conversations WHERE id = :cid"), {"cid": conv_b}).scalars().all() == []
            with pytest.raises(ProgrammingError):
                s.execute(
                    text(
                        "INSERT INTO rag_messages (id, conversation_id, user_id, role, content) "
                        "VALUES (:mid, :cid, :uid, 'user', 'rls hijack')"
                    ),
                    {"mid": f"msg-rls-{uuid.uuid4().hex[:6]}", "cid": conv_b, "uid": uid_b},
                )
    finally:
        with get_db() as s:
            s.execute(text("DELETE FROM rag_conversations WHERE id = :cid"), {"cid": conv_b})
            if uid_a and org_a:
                _cleanup_org_and_user(s, uid_a, org_a)
            if uid_b and org_b:
                _cleanup_org_and_user(s, uid_b, org_b)


def test_controlled_audit_archival_security_and_lifecycle():
    """Task 4: Verify isense_app is denied, legal holds block archival, and isense_archiver archives & checkpoints atomically."""
    # 1. isense_app must be denied EXECUTE on archive_audit_segment_fn
    with get_db() as s:
        s.execute(text("SET LOCAL ROLE isense_app"))
        with pytest.raises(ProgrammingError):
            PostgresRepository.archive_audit_segment_tx(
                s,
                chain_identity="AUDIT_EVENTS",
                cutoff_seq=1,
                segment_id=f"seg-denied-{uuid.uuid4().hex[:6]}",
            )

    # 2. Active legal hold must block archival (rolled-back transaction)
    from sqlalchemy.orm import Session
    from db.database import get_engine
    with Session(get_engine()) as s:
        try:
            hold_id = f"lh-arch-{uuid.uuid4().hex[:6]}"
            s.execute(
                text(
                    "INSERT INTO legal_holds (id, target_type, target_id, audit_event_seq, reason, placed_by, created_at, active) "
                    "VALUES (:id, 'audit_event', '1', 1, 'Archival hold test', 'qa-admin', NOW(), true)"
                ),
                {"id": hold_id},
            )
            s.execute(text("SET LOCAL ROLE isense_archiver"))
            with pytest.raises(Exception, match="LEGAL_HOLD_ACTIVE"):
                PostgresRepository.archive_audit_segment_tx(
                    s,
                    chain_identity="AUDIT_EVENTS",
                    cutoff_seq=1,
                    segment_id=f"seg-hold-{uuid.uuid4().hex[:6]}",
                )
        finally:
            s.rollback()

    # 3. Valid archival as isense_archiver creates segment, updates checkpoint, and deletes archived rows atomically (rolled back cleanly)
    with Session(get_engine()) as s:
        try:
            max_seq = s.execute(text("SELECT COALESCE(MAX(seq), 0) FROM audit_events")).scalar_one()
            if max_seq >= 2:
                seg_id = f"seg-test-{uuid.uuid4().hex[:6]}"
                s.execute(text("SET LOCAL ROLE isense_archiver"))
                res = PostgresRepository.archive_audit_segment_tx(
                    s,
                    chain_identity="AUDIT_EVENTS",
                    cutoff_seq=2,
                    segment_id=seg_id,
                )
                assert res["chainIdentity"] == "AUDIT_EVENTS"
                assert res["cutoffSeq"] == 2
                assert res["archivedCount"] == 2
                assert res["segmentId"] == seg_id
                assert len(res["segmentChecksum"]) == 64
                s.execute(text("RESET ROLE"))
                remaining = s.execute(text("SELECT count(*) FROM audit_events WHERE seq <= 2")).scalar_one()
                assert remaining == 0
                seg = s.execute(
                    text("SELECT end_seq FROM audit_archived_segments WHERE id = :sid"),
                    {"sid": seg_id},
                ).scalar_one()
                assert seg == 2
                chk = s.execute(
                    text("SELECT last_archived_seq FROM audit_chain_checkpoints WHERE id = :cid"),
                    {"cid": res["checkpointId"]},
                ).scalar_one()
                assert chk == 2
        finally:
            s.rollback()
