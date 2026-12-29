"""Stage 2.18: FIDO2/WebAuthn passkey credentials and challenges.

Revision ID: 0009_passkeys
Revises: 0008_account_security
"""
from __future__ import annotations
from alembic import op

revision = "0009_passkeys"
down_revision = "0008_account_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.passkey_credentials (
            id VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            credential_id TEXT NOT NULL UNIQUE,
            public_key TEXT NOT NULL,
            sign_count BIGINT NOT NULL DEFAULT 0,
            transports_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            device_name VARCHAR(160) NOT NULL DEFAULT 'Passkey',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_used_at TIMESTAMPTZ NULL,
            revoked_at TIMESTAMPTZ NULL
        );
        CREATE INDEX IF NOT EXISTS idx_passkey_user_active
            ON public.passkey_credentials(user_id, revoked_at, last_used_at DESC);

        CREATE TABLE IF NOT EXISTS public.webauthn_challenges (
            challenge_hash VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(64) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            challenge TEXT NOT NULL,
            purpose VARCHAR(24) NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            consumed_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT ck_webauthn_challenge_purpose CHECK (purpose IN ('registration', 'authentication'))
        );
        CREATE INDEX IF NOT EXISTS idx_webauthn_challenge_user_expiry
            ON public.webauthn_challenges(user_id, expires_at);

        GRANT SELECT, INSERT, UPDATE, DELETE ON public.passkey_credentials TO isense_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.webauthn_challenges TO isense_app;

        ALTER TABLE public.passkey_credentials ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.passkey_credentials FORCE ROW LEVEL SECURITY;
        ALTER TABLE public.webauthn_challenges ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.webauthn_challenges FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS rls_passkey_credentials_owner ON public.passkey_credentials;
        CREATE POLICY rls_passkey_credentials_owner ON public.passkey_credentials
            FOR ALL TO isense_app
            USING (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            )
            WITH CHECK (
                NULLIF(current_setting('app.current_user_id', true), '') IS NOT NULL
                AND user_id = NULLIF(current_setting('app.current_user_id', true), '')
            );

        DROP POLICY IF EXISTS rls_webauthn_challenges_owner ON public.webauthn_challenges;
        CREATE POLICY rls_webauthn_challenges_owner ON public.webauthn_challenges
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
    op.execute("DROP TABLE IF EXISTS public.webauthn_challenges; DROP TABLE IF EXISTS public.passkey_credentials;")
