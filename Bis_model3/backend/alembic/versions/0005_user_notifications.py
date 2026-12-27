"""Stage 2.15+: User notifications table with RLS and idempotency key.

Revision ID: 0005_user_notifications
Revises: 0004_stage2_15_perf_indexes
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op

revision = "0005_user_notifications"
down_revision = "0004_stage2_15_perf_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.user_notifications (
            id VARCHAR(64) PRIMARY KEY,
            recipient_user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            event_type VARCHAR(64) NOT NULL,
            title VARCHAR(255) NOT NULL,
            message TEXT NOT NULL,
            link_url VARCHAR(512) NOT NULL DEFAULT '/dashboard',
            application_id VARCHAR(64) NULL,
            document_id VARCHAR(64) NULL,
            idempotency_key VARCHAR(128) NOT NULL UNIQUE,
            is_read BOOLEAN NOT NULL DEFAULT FALSE,
            read_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS ix_user_notifications_recipient_unread
            ON public.user_notifications (recipient_user_id, is_read, created_at DESC);

        GRANT SELECT, INSERT, UPDATE, DELETE ON public.user_notifications TO isense_app;
        ALTER TABLE public.user_notifications ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.user_notifications FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS rls_user_notifications_select ON public.user_notifications;
        CREATE POLICY rls_user_notifications_select ON public.user_notifications
            FOR SELECT TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND recipient_user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_user_notifications_insert ON public.user_notifications;
        CREATE POLICY rls_user_notifications_insert ON public.user_notifications
            FOR INSERT TO isense_app
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND (
                    recipient_user_id = NULLIF(current_setting('app.current_user_id', true), '')
                    OR NULLIF(current_setting('app.current_role', true), '') = 'backend_service'
                )
            );

        DROP POLICY IF EXISTS rls_user_notifications_update ON public.user_notifications;
        CREATE POLICY rls_user_notifications_update ON public.user_notifications
            FOR UPDATE TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND recipient_user_id = NULLIF(current_setting('app.current_user_id', true), '')
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND recipient_user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_user_notifications_delete ON public.user_notifications;
        CREATE POLICY rls_user_notifications_delete ON public.user_notifications
            FOR DELETE TO isense_app
            USING (false);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.user_notifications;")
