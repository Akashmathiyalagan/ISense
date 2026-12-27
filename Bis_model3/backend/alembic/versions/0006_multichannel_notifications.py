"""Stage 2.16-prep: Multi-channel notification deliveries & Web Push subscriptions.

Revision ID: 0006_multichannel_notifications
Revises: 0005_user_notifications
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op

revision = "0006_multichannel_notifications"
down_revision = "0005_user_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.notification_deliveries (
            id VARCHAR(64) PRIMARY KEY,
            notification_id VARCHAR(64) NULL REFERENCES public.user_notifications(id) ON DELETE CASCADE,
            recipient_user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            event_id VARCHAR(128) NOT NULL,
            event_type VARCHAR(64) NOT NULL,
            priority VARCHAR(16) NOT NULL DEFAULT 'important',
            channel VARCHAR(32) NOT NULL,
            status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
            idempotency_key VARCHAR(160) NOT NULL UNIQUE,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            next_retry_at TIMESTAMPTZ NULL,
            last_attempt_at TIMESTAMPTZ NULL,
            provider_ref VARCHAR(255) NULL,
            provider_response_category VARCHAR(64) NULL,
            failure_category VARCHAR(64) NULL,
            error_summary VARCHAR(255) NULL,
            payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT ck_notif_deliv_priority CHECK (priority IN ('critical', 'important', 'routine')),
            CONSTRAINT ck_notif_deliv_channel CHECK (channel IN ('in_app', 'email', 'whatsapp', 'desktop_foreground', 'web_push')),
            CONSTRAINT ck_notif_deliv_status CHECK (status IN ('PENDING', 'PROCESSING', 'SENT_TO_PROVIDER', 'DELIVERED', 'RETRY_SCHEDULED', 'FAILED', 'PERMANENT_FAILURE'))
        );
        CREATE INDEX IF NOT EXISTS ix_notif_deliv_due
            ON public.notification_deliveries (status, next_retry_at);
        CREATE INDEX IF NOT EXISTS ix_notif_deliv_recipient
            ON public.notification_deliveries (recipient_user_id, created_at DESC);

        CREATE TABLE IF NOT EXISTS public.push_subscriptions (
            id VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            endpoint TEXT NOT NULL,
            endpoint_hash VARCHAR(64) NOT NULL,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            user_agent VARCHAR(255) NULL,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_push_sub_user_endpoint UNIQUE (user_id, endpoint_hash)
        );
        CREATE INDEX IF NOT EXISTS ix_push_sub_user_active
            ON public.push_subscriptions (user_id, active);

        GRANT SELECT, INSERT, UPDATE, DELETE ON public.notification_deliveries TO isense_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.push_subscriptions TO isense_app;

        ALTER TABLE public.notification_deliveries ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.notification_deliveries FORCE ROW LEVEL SECURITY;
        ALTER TABLE public.push_subscriptions ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.push_subscriptions FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS rls_notif_deliv_select ON public.notification_deliveries;
        CREATE POLICY rls_notif_deliv_select ON public.notification_deliveries
            FOR SELECT TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND (
                    recipient_user_id = NULLIF(current_setting('app.current_user_id', true), '')
                    OR NULLIF(current_setting('app.current_role', true), '') IN ('admin', 'super_admin', 'security_admin', 'backend_service')
                )
            );

        DROP POLICY IF EXISTS rls_notif_deliv_insert ON public.notification_deliveries;
        CREATE POLICY rls_notif_deliv_insert ON public.notification_deliveries
            FOR INSERT TO isense_app
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND NULLIF(current_setting('app.current_role', true), '') = 'backend_service'
            );

        DROP POLICY IF EXISTS rls_notif_deliv_update ON public.notification_deliveries;
        CREATE POLICY rls_notif_deliv_update ON public.notification_deliveries
            FOR UPDATE TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND NULLIF(current_setting('app.current_role', true), '') = 'backend_service'
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND NULLIF(current_setting('app.current_role', true), '') = 'backend_service'
            );

        DROP POLICY IF EXISTS rls_notif_deliv_delete ON public.notification_deliveries;
        CREATE POLICY rls_notif_deliv_delete ON public.notification_deliveries
            FOR DELETE TO isense_app
            USING (false);

        DROP POLICY IF EXISTS rls_push_sub_select ON public.push_subscriptions;
        CREATE POLICY rls_push_sub_select ON public.push_subscriptions
            FOR SELECT TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_push_sub_insert ON public.push_subscriptions;
        CREATE POLICY rls_push_sub_insert ON public.push_subscriptions
            FOR INSERT TO isense_app
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_push_sub_update ON public.push_subscriptions;
        CREATE POLICY rls_push_sub_update ON public.push_subscriptions
            FOR UPDATE TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_push_sub_delete ON public.push_subscriptions;
        CREATE POLICY rls_push_sub_delete ON public.push_subscriptions
            FOR DELETE TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.push_subscriptions;")
    op.execute("DROP TABLE IF EXISTS public.notification_deliveries;")
