"""Stage 2.18: Trusted device registry with tenant-enforced access.

Revision ID: 0007_trusted_devices
Revises: 0006_multichannel_notifications
"""
from __future__ import annotations

from alembic import op

revision = "0007_trusted_devices"
down_revision = "0006_multichannel_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.trusted_devices (
            id VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            device_token_hash VARCHAR(64) NOT NULL,
            device_name VARCHAR(160) NOT NULL DEFAULT 'Unknown browser',
            user_agent VARCHAR(512) NULL,
            last_ip VARCHAR(64) NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_login_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            revoked_at TIMESTAMPTZ NULL,
            CONSTRAINT uq_trusted_devices_token_hash UNIQUE (device_token_hash),
            CONSTRAINT ck_trusted_devices_token_hash_sha256 CHECK (length(device_token_hash) = 64)
        );

        CREATE INDEX IF NOT EXISTS ix_trusted_devices_user_id
            ON public.trusted_devices (user_id);
        CREATE INDEX IF NOT EXISTS idx_trusted_devices_user_active
            ON public.trusted_devices (user_id, revoked_at, last_seen_at DESC);

        GRANT SELECT, INSERT, UPDATE, DELETE ON public.trusted_devices TO isense_app;

        ALTER TABLE public.trusted_devices ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.trusted_devices FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS rls_trusted_devices_owner ON public.trusted_devices;
        CREATE POLICY rls_trusted_devices_owner ON public.trusted_devices
            FOR ALL TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.trusted_devices CASCADE")
