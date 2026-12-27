"""Complete 47-table Stage 2.13 schema, composite tenant constraints, and 47-table RLS policies.

Revision ID: 0002_stage2_13_complete_schema
Revises: 0001_initial_schema
Create Date: 2026-12-26
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from alembic import op
from sqlalchemy import text

from db.database import Base
import db.models  # noqa: F401

revision = "0002_stage2_13_complete_schema"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

ALL_47_TABLES: List[str] = [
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
]

# Common fail-closed GUC expressions
_UID = "NULLIF(current_setting('app.current_user_id', true), '')"
_ROLE = "NULLIF(current_setting('app.current_role', true), '')"
_FAIL_CLOSED = f"{_UID} IS NOT NULL"
_IS_ADMIN = f"{_ROLE} IN ('admin', 'super_admin')"
_IS_SUPER = f"{_ROLE} = 'super_admin'"
_IS_SEC_ADMIN = f"{_ROLE} IN ('security_admin', 'admin', 'super_admin')"
_IS_BACKEND = f"{_ROLE} = 'backend_service'"
_IS_AUTH_ONBOARDING = f"{_ROLE} IN ('backend_service', 'admin', 'super_admin')"


def _add_constraint_if_missing(bind, table: str, name: str, ddl: str) -> None:
    bind.execute(
        text(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint WHERE conname = '{name}'
                ) THEN
                    ALTER TABLE {table} ADD CONSTRAINT {name} {ddl};
                END IF;
            END $$;
            """
        )
    )


def _upgrade_legacy_0001_tables(bind) -> None:
    """Idempotently evolve tables that may already exist from 0001_initial_schema."""
    bind.execute(text("DROP TABLE IF EXISTS user_consents CASCADE;"))

    # manufacturer_profiles: evolve from user_id PK (0001) to org-scoped id PK (0002)
    has_mp_id = bind.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'manufacturer_profiles' AND column_name = 'id'"
        )
    ).scalar()
    if not has_mp_id:
        bind.execute(
            text(
                """
                ALTER TABLE manufacturer_profiles
                    ADD COLUMN IF NOT EXISTS id VARCHAR(64),
                    ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64),
                    ADD COLUMN IF NOT EXISTS is_foreign_manufacturer BOOLEAN NOT NULL DEFAULT FALSE,
                    ADD COLUMN IF NOT EXISTS status VARCHAR(32) NOT NULL DEFAULT 'active',
                    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
                UPDATE manufacturer_profiles
                SET id = COALESCE(id, 'mp-' || user_id),
                    organisation_id = COALESCE(organisation_id, 'org-' || user_id)
                WHERE id IS NULL OR organisation_id IS NULL;
                INSERT INTO organisations (id, name, country, status, extra_json, version, created_at, updated_at)
                SELECT DISTINCT organisation_id, 'Organisation ' || organisation_id, applicant_country, 'active', '{}'::jsonb, 1, NOW(), NOW()
                FROM manufacturer_profiles
                WHERE organisation_id IS NOT NULL
                ON CONFLICT (id) DO NOTHING;
                ALTER TABLE manufacturer_profiles DROP CONSTRAINT IF EXISTS manufacturer_profiles_pkey;
                ALTER TABLE manufacturer_profiles ALTER COLUMN id SET NOT NULL;
                ALTER TABLE manufacturer_profiles ALTER COLUMN organisation_id SET NOT NULL;
                ALTER TABLE manufacturer_profiles ALTER COLUMN user_id DROP NOT NULL;
                ALTER TABLE manufacturer_profiles ADD PRIMARY KEY (id);
                """
            )
        )
        _add_constraint_if_missing(
            bind,
            "manufacturer_profiles",
            "fk_mfg_profiles_org",
            "FOREIGN KEY (organisation_id) REFERENCES organisations(id) ON DELETE RESTRICT",
        )

    # users
    _add_constraint_if_missing(
        bind,
        "users",
        "ck_users_role",
        "CHECK (role IN ('manufacturer', 'reviewer', 'admin', 'security_admin', 'super_admin'))",
    )

    # support_tickets
    bind.execute(
        text(
            """
            ALTER TABLE support_tickets
                ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
            ALTER TABLE support_tickets ALTER COLUMN user_id DROP NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind,
        "support_tickets",
        "fk_support_tickets_org",
        "FOREIGN KEY (organisation_id) REFERENCES organisations(id) ON DELETE SET NULL",
    )

    # applications
    bind.execute(
        text(
            """
            ALTER TABLE applications
                ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS created_by_user_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS factory_id VARCHAR(64);
            UPDATE applications
            SET organisation_id = COALESCE(organisation_id, 'org-' || user_id),
                created_by_user_id = COALESCE(created_by_user_id, user_id)
            WHERE organisation_id IS NULL AND user_id IS NOT NULL;
            INSERT INTO organisations (id, name, country, status, extra_json, version, created_at, updated_at)
            SELECT DISTINCT organisation_id, 'Organisation ' || organisation_id, 'India', 'active', '{}'::jsonb, 1, NOW(), NOW()
            FROM applications
            WHERE organisation_id IS NOT NULL
            ON CONFLICT (id) DO NOTHING;
            ALTER TABLE applications ALTER COLUMN organisation_id SET NOT NULL;
            ALTER TABLE applications ALTER COLUMN user_id DROP NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind, "applications", "uq_apps_org_id", "UNIQUE (organisation_id, id)"
    )
    _add_constraint_if_missing(
        bind,
        "applications",
        "fk_apps_org",
        "FOREIGN KEY (organisation_id) REFERENCES organisations(id) ON DELETE RESTRICT",
    )
    _add_constraint_if_missing(
        bind,
        "applications",
        "fk_apps_org_factory",
        "FOREIGN KEY (organisation_id, factory_id) REFERENCES manufacturer_factories(organisation_id, id) ON DELETE RESTRICT",
    )
    bind.execute(text("CREATE INDEX IF NOT EXISTS idx_apps_org_status ON applications (organisation_id, status);"))

    # application_requirements
    bind.execute(
        text(
            """
            ALTER TABLE application_requirements ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64);
            UPDATE application_requirements ar
            SET organisation_id = a.organisation_id
            FROM applications a
            WHERE ar.application_id = a.id AND ar.organisation_id IS NULL;
            ALTER TABLE application_requirements ALTER COLUMN organisation_id SET NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind, "application_requirements", "uq_reqs_app_id", "UNIQUE (application_id, id)"
    )
    _add_constraint_if_missing(
        bind,
        "application_requirements",
        "fk_reqs_org_app",
        "FOREIGN KEY (organisation_id, application_id) REFERENCES applications(organisation_id, id) ON DELETE RESTRICT",
    )

    # application_documents
    bind.execute(
        text(
            """
            ALTER TABLE application_documents
                ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
            UPDATE application_documents ad
            SET organisation_id = a.organisation_id
            FROM applications a
            WHERE ad.application_id = a.id AND ad.organisation_id IS NULL;
            ALTER TABLE application_documents ALTER COLUMN organisation_id SET NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind, "application_documents", "uq_docs_org_id", "UNIQUE (organisation_id, id)"
    )
    _add_constraint_if_missing(
        bind,
        "application_documents",
        "fk_docs_org_app",
        "FOREIGN KEY (organisation_id, application_id) REFERENCES applications(organisation_id, id) ON DELETE RESTRICT",
    )
    _add_constraint_if_missing(
        bind,
        "application_documents",
        "fk_docs_app_req",
        "FOREIGN KEY (application_id, requirement_id) REFERENCES application_requirements(application_id, id) ON DELETE SET NULL",
    )

    # document_analysis_results & document_validation_history
    for tbl, fk_name in (
        ("document_analysis_results", "fk_doc_analysis_org_doc"),
        ("document_validation_history", "fk_doc_val_hist_org_doc"),
    ):
        bind.execute(
            text(
                f"""
                ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64);
                UPDATE {tbl} t
                SET organisation_id = ad.organisation_id
                FROM application_documents ad
                WHERE t.document_id = ad.id AND t.organisation_id IS NULL;
                ALTER TABLE {tbl} ALTER COLUMN organisation_id SET NOT NULL;
                """
            )
        )
        _add_constraint_if_missing(
            bind,
            tbl,
            fk_name,
            "FOREIGN KEY (organisation_id, document_id) REFERENCES application_documents(organisation_id, id) ON DELETE RESTRICT",
        )

    # regulatory_snapshots
    bind.execute(
        text(
            """
            ALTER TABLE regulatory_snapshots ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64);
            UPDATE regulatory_snapshots rs
            SET organisation_id = a.organisation_id
            FROM applications a
            WHERE rs.application_id = a.id AND rs.organisation_id IS NULL;
            ALTER TABLE regulatory_snapshots ALTER COLUMN organisation_id SET NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind, "regulatory_snapshots", "uq_reg_snaps_org_id", "UNIQUE (organisation_id, snapshot_id)"
    )
    _add_constraint_if_missing(
        bind,
        "regulatory_snapshots",
        "fk_reg_snaps_org_app",
        "FOREIGN KEY (organisation_id, application_id) REFERENCES applications(organisation_id, id) ON DELETE RESTRICT",
    )

    # regulatory_evaluation_history
    bind.execute(
        text(
            """
            ALTER TABLE regulatory_evaluation_history ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64);
            UPDATE regulatory_evaluation_history reh
            SET organisation_id = a.organisation_id
            FROM applications a
            WHERE reh.application_id = a.id AND reh.organisation_id IS NULL;
            ALTER TABLE regulatory_evaluation_history ALTER COLUMN organisation_id SET NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind,
        "regulatory_evaluation_history",
        "fk_reg_eval_org_app",
        "FOREIGN KEY (organisation_id, application_id) REFERENCES applications(organisation_id, id) ON DELETE RESTRICT",
    )
    _add_constraint_if_missing(
        bind,
        "regulatory_evaluation_history",
        "fk_reg_eval_org_snap",
        "FOREIGN KEY (organisation_id, snapshot_id) REFERENCES regulatory_snapshots(organisation_id, snapshot_id) ON DELETE RESTRICT",
    )

    # audit columns
    bind.execute(
        text(
            """
            ALTER TABLE business_audit_events
                ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS hash_version VARCHAR(32) NOT NULL DEFAULT 'PG_CENTRAL_V1';
            CREATE INDEX IF NOT EXISTS idx_pg_biz_org ON business_audit_events (organisation_id);
            ALTER TABLE security_events
                ADD COLUMN IF NOT EXISTS hash_version VARCHAR(32) NOT NULL DEFAULT 'PG_CENTRAL_V1';
            """
        )
    )

    # legal_holds typed nullable FKs
    bind.execute(
        text(
            """
            ALTER TABLE legal_holds
                ADD COLUMN IF NOT EXISTS organisation_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS user_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS application_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS document_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS audit_event_seq BIGINT,
                ADD COLUMN IF NOT EXISTS business_audit_event_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS security_event_id VARCHAR(64),
                ADD COLUMN IF NOT EXISTS released_at TIMESTAMPTZ,
                ADD COLUMN IF NOT EXISTS released_by VARCHAR(64),
                ADD COLUMN IF NOT EXISTS release_reason TEXT;
            ALTER TABLE legal_holds ALTER COLUMN target_id DROP NOT NULL;
            """
        )
    )
    _add_constraint_if_missing(
        bind,
        "legal_holds",
        "ck_legal_holds_target_type",
        "CHECK (target_type IN ('organisation', 'user', 'application', 'document', 'audit_event', 'business_audit_event', 'security_event'))",
    )
    _add_constraint_if_missing(
        bind,
        "legal_holds",
        "ck_legal_holds_single_target",
        "CHECK (num_nonnulls(organisation_id, user_id, application_id, document_id, audit_event_seq, business_audit_event_id, security_event_id) = 1)",
    )
    _add_constraint_if_missing(
        bind,
        "legal_holds",
        "ck_legal_holds_target_match",
        "CHECK ("
        "(target_type = 'organisation' AND organisation_id IS NOT NULL) OR "
        "(target_type = 'user' AND user_id IS NOT NULL) OR "
        "(target_type = 'application' AND application_id IS NOT NULL) OR "
        "(target_type = 'document' AND document_id IS NOT NULL) OR "
        "(target_type = 'audit_event' AND audit_event_seq IS NOT NULL) OR "
        "(target_type = 'business_audit_event' AND business_audit_event_id IS NOT NULL) OR "
        "(target_type = 'security_event' AND security_event_id IS NOT NULL)"
        ")",
    )
    for col, ref, cname in (
        ("organisation_id", "organisations(id)", "fk_lh_org"),
        ("user_id", "users(id)", "fk_lh_user"),
        ("application_id", "applications(id)", "fk_lh_app"),
        ("document_id", "application_documents(id)", "fk_lh_doc"),
        ("audit_event_seq", "audit_events(seq)", "fk_lh_audit_seq"),
        ("business_audit_event_id", "business_audit_events(event_id)", "fk_lh_biz_evt"),
        ("security_event_id", "security_events(event_id)", "fk_lh_sec_evt"),
    ):
        _add_constraint_if_missing(
            bind, "legal_holds", cname, f"FOREIGN KEY ({col}) REFERENCES {ref} ON DELETE RESTRICT"
        )

    # security_notifications 8-state outbox columns
    bind.execute(
        text(
            """
            ALTER TABLE security_notifications
                ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128),
                ADD COLUMN IF NOT EXISTS max_attempts INTEGER NOT NULL DEFAULT 3,
                ADD COLUMN IF NOT EXISTS next_retry_at TIMESTAMPTZ,
                ADD COLUMN IF NOT EXISTS locked_by VARCHAR(128),
                ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ,
                ADD COLUMN IF NOT EXISTS provider_message_id VARCHAR(255),
                ADD COLUMN IF NOT EXISTS manual_requeue_count INTEGER NOT NULL DEFAULT 0,
                ADD COLUMN IF NOT EXISTS accepted_at VARCHAR(64);
            CREATE INDEX IF NOT EXISTS idx_sec_notif_claim ON security_notifications (status, next_retry_at);
            CREATE UNIQUE INDEX IF NOT EXISTS uq_sec_notif_active_delivery
                ON security_notifications (alert_id, recipient, channel)
                WHERE status IN ('PENDING', 'PROCESSING', 'RETRY_SCHEDULED', 'ACCEPTED', 'DELIVERED');
            """
        )
    )
    _add_constraint_if_missing(
        bind, "security_notifications", "uq_sec_notif_idem_key", "UNIQUE (idempotency_key)"
    )
    _add_constraint_if_missing(
        bind,
        "security_notifications",
        "ck_sec_notif_status",
        "CHECK (status IN ('PENDING', 'PROCESSING', 'ACCEPTED', 'DELIVERED', 'RETRY_SCHEDULED', 'FAILED', 'EXHAUSTED', 'DEAD_LETTER'))",
    )


def _create_rls_helpers(bind) -> None:
    """Create SECURITY DEFINER helpers to prevent self-referential RLS recursion."""
    bind.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION app_is_org_member(org_id VARCHAR)
            RETURNS BOOLEAN
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT EXISTS (
                    SELECT 1 FROM organisation_memberships om
                    WHERE om.organisation_id = org_id
                      AND om.user_id = NULLIF(current_setting('app.current_user_id', true), '')
                      AND om.status = 'active'
                );
            $$;

            CREATE OR REPLACE FUNCTION app_is_org_admin(org_id VARCHAR)
            RETURNS BOOLEAN
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT EXISTS (
                    SELECT 1 FROM organisation_memberships om
                    WHERE om.organisation_id = org_id
                      AND om.user_id = NULLIF(current_setting('app.current_user_id', true), '')
                      AND om.status = 'active'
                      AND om.member_role IN ('OWNER', 'ADMIN')
                );
            $$;

            CREATE OR REPLACE FUNCTION app_is_air_for_org(org_id VARCHAR, app_id VARCHAR DEFAULT NULL)
            RETURNS BOOLEAN
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT EXISTS (
                    SELECT 1 FROM authorised_representatives ar
                    WHERE ar.organisation_id = org_id
                      AND ar.representative_user_id = NULLIF(current_setting('app.current_user_id', true), '')
                      AND ar.status = 'active'
                      AND (ar.expires_at IS NULL OR ar.expires_at > NOW())
                      AND ar.revoked_at IS NULL
                      AND (
                          ar.scope_type = 'organisation'
                          OR (app_id IS NOT NULL AND ar.application_id = app_id)
                      )
                );
            $$;

            CREATE OR REPLACE FUNCTION app_is_assigned_reviewer_for_app(app_id VARCHAR)
            RETURNS BOOLEAN
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT EXISTS (
                    SELECT 1 FROM reviewer_assignments ra
                    WHERE ra.application_id = app_id
                      AND ra.reviewer_id = NULLIF(current_setting('app.current_user_id', true), '')
                      AND ra.status = 'active'
                );
            $$;

            CREATE OR REPLACE FUNCTION app_is_assigned_reviewer_for_org(org_id VARCHAR)
            RETURNS BOOLEAN
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT EXISTS (
                    SELECT 1
                    FROM reviewer_assignments ra
                    JOIN applications a ON a.id = ra.application_id
                    WHERE a.organisation_id = org_id
                      AND ra.reviewer_id = NULLIF(current_setting('app.current_user_id', true), '')
                      AND ra.status = 'active'
                );
            $$;

            CREATE OR REPLACE FUNCTION app_is_assigned_reviewer_for_doc(doc_id VARCHAR)
            RETURNS BOOLEAN
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT EXISTS (
                    SELECT 1
                    FROM application_documents ad
                    JOIN reviewer_assignments ra ON ra.application_id = ad.application_id
                    WHERE ad.id = doc_id
                      AND ra.reviewer_id = NULLIF(current_setting('app.current_user_id', true), '')
                      AND ra.status = 'active'
                );
            $$;
            """
        )
    )


def _policy_spec() -> Dict[str, Dict[str, str]]:
    """Per-table SELECT/INSERT/UPDATE/DELETE expressions matching Stage 2.13.0.6 Section 5."""
    org_select = "app_is_org_member(organisation_id) OR app_is_air_for_org(organisation_id) OR app_is_assigned_reviewer_for_org(organisation_id) OR " + _IS_ADMIN
    app_select = "app_is_org_member(organisation_id) OR app_is_air_for_org(organisation_id, application_id) OR app_is_assigned_reviewer_for_app(application_id) OR " + _IS_ADMIN
    doc_select = "app_is_org_member(organisation_id) OR app_is_air_for_org(organisation_id) OR app_is_assigned_reviewer_for_doc(document_id) OR " + _IS_ADMIN

    return {
        "organisations": {
            "SELECT": f"app_is_org_member(id) OR app_is_air_for_org(id) OR app_is_assigned_reviewer_for_org(id) OR {_IS_ADMIN}",
            "INSERT": _IS_AUTH_ONBOARDING,
            "UPDATE": f"app_is_org_admin(id) OR {_IS_ADMIN}",
        },
        "organisation_memberships": {
            "SELECT": f"user_id = {_UID} OR app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
            "INSERT": f"app_is_org_admin(organisation_id) OR {_IS_AUTH_ONBOARDING}",
            "UPDATE": f"app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
        },
        "users": {
            "SELECT": f"id = {_UID} OR {_IS_SEC_ADMIN}",
            "INSERT": _IS_AUTH_ONBOARDING,
            "UPDATE": f"id = {_UID} OR {_IS_ADMIN}",
        },
        "manufacturer_profiles": {
            "SELECT": org_select,
            "INSERT": f"app_is_org_admin(organisation_id) OR {_IS_AUTH_ONBOARDING}",
            "UPDATE": f"app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
        },
        "manufacturer_factories": {
            "SELECT": org_select,
            "INSERT": f"app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
            "UPDATE": f"app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
        },
        "authorised_representatives": {
            "SELECT": f"app_is_org_member(organisation_id) OR representative_user_id = {_UID} OR {_IS_ADMIN}",
            "INSERT": f"app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
            "UPDATE": f"app_is_org_admin(organisation_id) OR {_IS_ADMIN}",
        },
        "user_sessions": {
            "SELECT": f"user_id = {_UID} OR {_IS_ADMIN}",
            "INSERT": _IS_BACKEND,
            "UPDATE": f"user_id = {_UID} OR {_IS_AUTH_ONBOARDING}",
            "DELETE": _IS_BACKEND,
        },
        "password_reset_tokens": {"SELECT": _IS_BACKEND, "INSERT": _IS_BACKEND, "UPDATE": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "rate_limit_events": {"SELECT": _IS_BACKEND, "INSERT": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "pending_registrations": {"SELECT": _IS_BACKEND, "INSERT": _IS_BACKEND, "UPDATE": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "otp_challenges": {"SELECT": _IS_BACKEND, "INSERT": _IS_BACKEND, "UPDATE": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "account_tombstones": {"SELECT": _IS_SEC_ADMIN + f" OR {_IS_BACKEND}", "INSERT": _IS_BACKEND},
        "whatsapp_links": {
            "SELECT": f"user_id = {_UID} OR {_IS_ADMIN}",
            "INSERT": f"user_id = {_UID} OR {_IS_BACKEND}",
            "UPDATE": f"user_id = {_UID} OR {_IS_BACKEND}",
        },
        "whatsapp_otp_challenges": {"SELECT": _IS_BACKEND, "INSERT": _IS_BACKEND, "UPDATE": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "whatsapp_questionnaire_sessions": {"SELECT": _IS_BACKEND, "INSERT": _IS_BACKEND, "UPDATE": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "support_tickets": {
            "SELECT": f"user_id = {_UID} OR {_IS_ADMIN}",
            "INSERT": f"user_id = {_UID}",
            "UPDATE": f"user_id = {_UID} OR {_IS_ADMIN}",
        },
        "consent_policies": {"SELECT": "TRUE", "INSERT": _IS_ADMIN},
        "consent_events": {
            "SELECT": f"user_id = {_UID} OR {_IS_ADMIN}",
            "INSERT": f"user_id = {_UID}",
        },
        "legal_holds": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_SEC_ADMIN, "UPDATE": _IS_SEC_ADMIN},
        "legal_hold_history": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_SEC_ADMIN},
        "applications": {
            "SELECT": f"app_is_org_member(organisation_id) OR app_is_air_for_org(organisation_id, id) OR app_is_assigned_reviewer_for_app(id) OR {_IS_ADMIN}",
            "INSERT": f"app_is_org_member(organisation_id) OR {_IS_ADMIN}",
            "UPDATE": f"app_is_org_member(organisation_id) OR app_is_assigned_reviewer_for_app(id) OR {_IS_ADMIN}",
        },
        "application_requirements": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR {_IS_AUTH_ONBOARDING}",
            "UPDATE": f"app_is_org_member(organisation_id) OR app_is_assigned_reviewer_for_app(application_id) OR {_IS_ADMIN}",
        },
        "application_documents": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR {_IS_ADMIN}",
            "UPDATE": f"app_is_org_member(organisation_id) OR app_is_assigned_reviewer_for_app(application_id) OR {_IS_ADMIN}",
        },
        "document_versions": {
            "SELECT": doc_select,
            "INSERT": f"app_is_org_member(organisation_id) OR {_IS_AUTH_ONBOARDING}",
        },
        "document_analysis_results": {"SELECT": doc_select, "INSERT": _IS_AUTH_ONBOARDING},
        "document_validation_history": {
            "SELECT": doc_select,
            "INSERT": f"app_is_assigned_reviewer_for_doc(document_id) OR {_IS_ADMIN}",
        },
        "application_activities": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR app_is_assigned_reviewer_for_app(application_id) OR {_IS_AUTH_ONBOARDING}",
        },
        "application_revisions": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR {_IS_ADMIN}",
        },
        "application_ai_research_history": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR {_IS_AUTH_ONBOARDING}",
        },
        "reviewer_assignments": {
            "SELECT": f"reviewer_id = {_UID} OR {_IS_ADMIN}",
            "INSERT": _IS_ADMIN,
            "UPDATE": _IS_ADMIN,
        },
        "regulatory_schemes": {"SELECT": "TRUE", "INSERT": _IS_ADMIN, "UPDATE": _IS_ADMIN},
        "regulatory_sources": {"SELECT": "TRUE", "INSERT": _IS_ADMIN, "UPDATE": _IS_ADMIN},
        "regulatory_source_versions": {"SELECT": "TRUE", "INSERT": _IS_ADMIN},
        "regulatory_snapshots": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR app_is_assigned_reviewer_for_app(application_id) OR {_IS_AUTH_ONBOARDING}",
        },
        "regulatory_evaluation_history": {
            "SELECT": app_select,
            "INSERT": f"app_is_org_member(organisation_id) OR app_is_assigned_reviewer_for_app(application_id) OR {_IS_AUTH_ONBOARDING}",
        },
        "rag_conversations": {
            "SELECT": f"user_id = {_UID}",
            "INSERT": f"user_id = {_UID}",
            "UPDATE": f"user_id = {_UID}",
        },
        "rag_messages": {
            "SELECT": f"user_id = {_UID}",
            "INSERT": f"user_id = {_UID}",
        },
        "audit_actor_labels": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND, "UPDATE": _IS_BACKEND},
        "audit_events": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "business_audit_events": {
            "SELECT": (
                f"{_IS_SEC_ADMIN} OR actor_id = {_UID} "
                f"OR (organisation_id IS NOT NULL AND app_is_org_member(organisation_id)) "
                f"OR (application_id IS NOT NULL AND app_is_assigned_reviewer_for_app(application_id))"
            ),
            "INSERT": _IS_BACKEND,
            "DELETE": _IS_BACKEND,
        },
        "security_events": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND, "DELETE": _IS_BACKEND},
        "audit_chain_checkpoints": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND},
        "audit_archived_segments": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND},
        "security_alerts": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND, "UPDATE": _IS_SEC_ADMIN},
        "security_alert_history": {"SELECT": _IS_SEC_ADMIN, "INSERT": f"{_IS_SEC_ADMIN} OR {_IS_BACKEND}"},
        "security_notifications": {"SELECT": _IS_SEC_ADMIN, "INSERT": _IS_BACKEND, "UPDATE": f"{_IS_SEC_ADMIN} OR {_IS_BACKEND}"},
        "migration_quarantine": {"SELECT": _IS_ADMIN, "INSERT": _IS_BACKEND, "UPDATE": _IS_ADMIN},
    }


def _apply_rls(bind) -> None:
    # Create non-bypass runtime role
    bind.execute(
        text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'isense_app') THEN
                    CREATE ROLE isense_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                ELSE
                    ALTER ROLE isense_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                END IF;
            END $$;
            GRANT USAGE ON SCHEMA public TO isense_app;
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO isense_app;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO isense_app;
            """
        )
    )
    _create_rls_helpers(bind)

    specs = _policy_spec()
    for table in ALL_47_TABLES:
        bind.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;"))
        bind.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;"))
        ops = specs[table]
        for op_name in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            pol_name = f"rls_{table}_{op_name.lower()}"
            bind.execute(text(f"DROP POLICY IF EXISTS {pol_name} ON {table};"))
            expr = ops.get(op_name)
            if not expr:
                # Explicitly deny unpermitted operations (fail-closed)
                clause = "USING (FALSE)" if op_name in ("SELECT", "UPDATE", "DELETE") else "WITH CHECK (FALSE)"
            else:
                guarded = f"({_FAIL_CLOSED}) AND ({expr})"
                if op_name == "SELECT" or op_name == "DELETE":
                    clause = f"USING ({guarded})"
                elif op_name == "INSERT":
                    clause = f"WITH CHECK ({guarded})"
                else:
                    clause = f"USING ({guarded}) WITH CHECK ({guarded})"
            bind.execute(text(f"CREATE POLICY {pol_name} ON {table} FOR {op_name} TO isense_app {clause};"))


def upgrade() -> None:
    bind = op.get_bind()
    # 1. Create parent/independent tables needed before altering legacy 0001 tables
    pre_tables = [
        Base.metadata.tables[t]
        for t in (
            "organisations",
            "manufacturer_factories",
            "audit_events",
            "consent_policies",
            "audit_chain_checkpoints",
        )
        if t in Base.metadata.tables
    ]
    Base.metadata.create_all(bind=bind, tables=pre_tables, checkfirst=True)
    # 2. Evolve any legacy 0001 tables (add organisation_id, composite UNIQUE/FKs, etc.)
    _upgrade_legacy_0001_tables(bind)
    # 3. Create all remaining new tables (now that parent composite UNIQUEs exist)
    Base.metadata.create_all(bind=bind, checkfirst=True)
    # 4. Apply isense_app role + 47-table FORCE ROW LEVEL SECURITY policies
    _apply_rls(bind)


def downgrade() -> None:
    bind = op.get_bind()
    for table in ALL_47_TABLES:
        for op_name in ("select", "insert", "update", "delete"):
            bind.execute(text(f"DROP POLICY IF EXISTS rls_{table}_{op_name} ON {table};"))
        bind.execute(text(f"ALTER TABLE IF EXISTS {table} NO FORCE ROW LEVEL SECURITY;"))
        bind.execute(text(f"ALTER TABLE IF EXISTS {table} DISABLE ROW LEVEL SECURITY;"))

    for fn in (
        "app_is_org_member(VARCHAR)",
        "app_is_org_admin(VARCHAR)",
        "app_is_air_for_org(VARCHAR, VARCHAR)",
        "app_is_assigned_reviewer_for_app(VARCHAR)",
        "app_is_assigned_reviewer_for_org(VARCHAR)",
        "app_is_assigned_reviewer_for_doc(VARCHAR)",
    ):
        bind.execute(text(f"DROP FUNCTION IF EXISTS {fn};"))

    bind.execute(
        text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'isense_app') THEN
                    REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM isense_app;
                    REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM isense_app;
                    REVOKE USAGE ON SCHEMA public FROM isense_app;
                END IF;
            END $$;
            """
        )
    )

    # Drop new tables introduced in Stage 2.13 Phase 1-2 (reverse dependency order)
    new_tables = [
        "migration_quarantine",
        "audit_archived_segments",
        "audit_chain_checkpoints",
        "audit_events",
        "audit_actor_labels",
        "rag_messages",
        "rag_conversations",
        "application_ai_research_history",
        "application_revisions",
        "application_activities",
        "document_versions",
        "legal_hold_history",
        "consent_events",
        "consent_policies",
        "whatsapp_questionnaire_sessions",
        "whatsapp_otp_challenges",
        "rate_limit_events",
        "password_reset_tokens",
        "authorised_representatives",
        "manufacturer_factories",
        "organisation_memberships",
        "organisations",
    ]
    for tbl in new_tables:
        bind.execute(text(f"DROP TABLE IF EXISTS {tbl} CASCADE;"))
