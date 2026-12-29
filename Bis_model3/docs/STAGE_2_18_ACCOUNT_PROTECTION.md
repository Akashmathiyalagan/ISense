# Stage 2.18 — Account Protection & Trusted Devices

## Scope of this increment

This increment establishes the first trusted-device foundation for ISense.

### Implemented

- Added the PostgreSQL `trusted_devices` table through Alembic revision `0007_trusted_devices`.
- Enabled and forced PostgreSQL row-level security on the table.
- Restricted device records to the authenticated user's `app.current_user_id` context through the `isense_app` runtime role.
- After successful password login, the backend recognises a previously registered browser using a random, opaque, HttpOnly device cookie.
- Only a SHA-256 hash of the device cookie is stored in PostgreSQL. The raw device token is not persisted.
- Records a best-effort device label, user-agent, IP address and timestamps.
- Added authenticated endpoints:
  - `GET /api/devices` — list up to 50 active remembered devices for the current account.
  - `DELETE /api/devices/{device_id}` — revoke a remembered device belonging to the current account.
- Added a device inventory section to Account Settings → Security.
- Added focused tests for browser/platform labelling, new-device registration, existing-device recognition and the no-database path.

## Security boundary — important

A remembered-device cookie is a **recognition signal**, not a strong authentication factor. It can be deleted, copied by malware or stolen from a compromised browser. IP address and user-agent are metadata only; neither proves device identity.

This increment does **not** yet:
- enforce TOTP, passkeys or WebAuthn;
- require step-up verification for an unknown device;
- change the existing password-reset flow;
- terminate already active sessions when a device is revoked;
- send a user-facing new-device security notification;
- provide lost-device account recovery beyond existing email/WhatsApp recovery.

Therefore, this increment must not be described as complete Google-style two-step verification or production-complete account protection. Device recognition must never be used to bypass a future MFA challenge.

## Required next increments

1. Add TOTP authenticator enrolment, confirmation, challenge and recovery codes.
2. Require step-up verification for new or high-risk logins and password-reset completion, while preserving account recovery.
3. Bind active sessions to device records so revoking a device can revoke its sessions.
4. Add security notifications and an account activity timeline.
5. Add WebAuthn/passkeys after MFA and recovery flows are stable.
6. Run PostgreSQL migration/integration tests, backend tests, frontend type-check/build and security regression tests.

## Operational note

Apply Alembic migration `0007_trusted_devices` before deploying this code. No deployment, merge or production database migration was performed as part of this branch work.
