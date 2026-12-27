"""Stage 2.15: Composite performance indexes for real query patterns.

Revision ID: 0004_stage2_15_performance_indexes
Revises: 0003_stage2_13_closure_hardening
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op

revision = "0004_stage2_15_perf_indexes"
down_revision = "0003_stage2_13_closure_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_applications_org_updated "
        "ON public.applications (organisation_id, updated_at DESC);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_app_docs_app_status "
        "ON public.application_documents (application_id, status);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_biz_audit_app_seq "
        "ON public.business_audit_events (application_id, seq DESC);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_app_activities_app_created "
        "ON public.application_activities (application_id, created_at DESC);"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS public.ix_app_activities_app_created;")
    op.execute("DROP INDEX IF EXISTS public.ix_biz_audit_app_seq;")
    op.execute("DROP INDEX IF EXISTS public.ix_app_docs_app_status;")
    op.execute("DROP INDEX IF EXISTS public.ix_applications_org_updated;")
