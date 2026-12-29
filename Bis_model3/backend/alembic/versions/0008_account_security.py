"""Stage 2.18: TOTP MFA, login challenges and device-bound sessions.

Revision ID: 0008_account_security
Revises: 0007_trusted_devices
"""
from __future__ import annotations
from alembic import op

revision = "0008_account_security"
down_revision = "0007_trusted_devices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.user_sessions
            ADD COLUMN IF NOT EXISTS device_id VARCHAR(64)
            REFERENCES public.trusted_devices(id) ON DELETE SET NULL;
        CREATE INDEX IF NOT EXISTS ix_user_sessions_device_id
            ON public.user_sessions(device_id);

        -- Existing sessions have no trusted-device binding. Force a clean
        -- re-authentication so every post-migration session is device-bound.
        UPDATE public.user_sessions SET revoked = TRUE WHERE revoked = FALSE;

        CREATE TABLE IF NOT EXISTS public.account_security (
            user_id VARCHAR(64) PRIMARY KEY REFERENCES public.users(id) ON DELETE CASCADE,
            totp_secret_enc TEXT NULL,
            pending_totp_secret_enc TEXT NULL,
            pending_totp_expires_at TIMESTAMPTZ NULL,
            totp_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            recovery_codes_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS public.login_challenges (
            token_hash VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            challenge_type VARCHAR(16) NOT NULL,
            otp_hash VARCHAR(128) NULL,
            otp_salt VARCHAR(64) NULL,
            browser_binding_hash VARCHAR(64) NULL,
            user_agent VARCHAR(512) NULL,
            ip_address VARCHAR(64) NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            consumed_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT ck_login_challenge_type CHECK (challenge_type IN ('totp', 'email')),
            CONSTRAINT ck_login_challenge_attempts CHECK (attempts <= max_attempts)
        );
        CREATE INDEX IF NOT EXISTS idx_login_challenge_user_expiry
            ON public.login_challenges(user_id, expires_at);

        GRANT SELECT, INSERT, UPDATE, DELETE ON public.account_security TO isense_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.login_challenges TO isense_app;

        ALTER TABLE public.account_security ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.account_security FORCE ROW LEVEL SECURITY;
        ALTER TABLE public.login_challenges ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.login_challenges FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS rls_account_security_owner ON public.account_security;
        CREATE POLICY rls_account_security_owner ON public.account_security
            FOR ALL TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_login_challenges_owner ON public.login_challenges;
        CREATE POLICY rls_login_challenges_owner ON public.login_challenges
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
    op.execute(
        """
        DROP TABLE IF EXISTS public.login_challenges;
        DROP TABLE IF EXISTS public.account_security;
        ALTER TABLE public.user_sessions DROP COLUMN IF EXISTS device_id;
        """
    )
