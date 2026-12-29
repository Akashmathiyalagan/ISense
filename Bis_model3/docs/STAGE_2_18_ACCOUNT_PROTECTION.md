# Stage 2.18 — Account Protection & Trusted Devices

## Implemented scope

This branch extends ISense authentication with trusted browser recognition, step-up verification, TOTP authenticator support, one-time recovery codes, WebAuthn passkeys, session-to-device binding, security notifications and an account security activity view.

### 1. Trusted devices

- PostgreSQL `trusted_devices` table with forced RLS.
- Random opaque HttpOnly, SameSite=Lax device cookie; only its SHA-256 hash is persisted.
- Browser/platform label, user-agent, last IP and timestamps.
- Authenticated inventory and device revocation in Account Settings → Security.
- Revoking a device also revokes all persisted sessions bound to that device.
- Authenticated requests re-check the persistent session and its device revocation state.

A browser cookie is a remembered-browser signal, not cryptographic proof of a physical device. It can be lost or stolen from a compromised browser. IP and user-agent are contextual metadata only.

### 2. New-device step-up verification

After a valid password:
- A recognised browser on the same network can continue through the normal session flow.
- A recognised browser arriving from a materially different network (IPv4 /24 or IPv6 /64 prefix change) must complete step-up verification; this is a risk signal, not a permanent block.
- An unrecognised browser must complete a second step before a session is created.
- If TOTP is enabled, the user enters an authenticator code or one unused recovery code.
- Otherwise, ISense sends a short-lived email OTP to the registered address.
- Challenge tokens are random, stored as SHA-256 hashes, scoped to the user with RLS, expire after ten minutes and permit at most five code attempts.
- A separate short-lived HttpOnly browser-binding cookie ensures the step-up challenge is completed in the browser that initiated it.
- Verification requests are rate limited.

No authenticated session is issued before the step-up challenge succeeds.

### 3. Authenticator-app TOTP

- RFC 6238-compatible six-digit TOTP (30-second time step; ±1 step tolerance).
- TOTP secret encrypted at rest using Fernet.
- Separate `ISENSE_MFA_ENCRYPTION_KEY` configuration; never store the raw secret in the database.
- Authenticator setup requires the current password and confirmation of a valid TOTP code within ten minutes.
- Disabling TOTP requires the current password and a valid TOTP or unused recovery code.

### 4. Recovery codes

- Ten random one-time recovery codes are generated when TOTP is enabled.
- Only salted PBKDF2-HMAC-SHA256 hashes are stored.
- A successful use removes that code.
- Users can rotate the recovery codes after proving possession of the authenticator or an existing recovery code.
- The UI displays newly generated codes once and provides a copy action.

Users must store recovery codes securely and separately from the device holding the authenticator. If all authenticators and recovery codes are lost, recovery requires support-assisted identity verification; this branch does not yet implement an automated delayed recovery workflow.

### 5. WebAuthn / passkeys

- Backend WebAuthn registration and assertion verification.
- Browser-native WebAuthn APIs used by the frontend (no third-party browser runtime dependency).
- User verification is required.
- Credential public keys, credential IDs and signature counters are persisted in an RLS-protected table.
- Passkeys can be registered and removed in Account Settings → Security.
- Passkey sign-in is available on the login screen after entering the account email.
- Passkey login still checks account status and deleted-account tombstones.
- Passkey sign-in creates a normal ISense session and registers/binds the browser device.

### 6. Session binding and revocation

- `user_sessions.device_id` associates a session with the remembered browser.
- Migration 0008 revokes pre-existing unbound sessions so users must sign in again after upgrade.
- Authenticated API requests validate the persistent session row and check that its bound device has not been revoked.
- Device revocation marks bound PostgreSQL sessions revoked and removes the local in-process session entries.
- Password reset continues to revoke all existing sessions.

### 7. Notifications and security activity

- New-device login creates an in-app/multi-channel security notification through the existing notification orchestrator.
- Security events (new-device challenge, login step-up, TOTP, passkey and device revocation) are written through the existing append-only audit service.
- The Security settings section displays the user's recent authentication/security audit events.

## Environment configuration

Add the following to the local `Bis_model3/.env` file. Do not commit real secrets.

```dotenv
# Generate once; keep the same value across restarts and all backend workers.
ISENSE_MFA_ENCRYPTION_KEY=<Fernet key>

# Must match the browser origin used to open ISense.
WEBAUTHN_RP_ID=localhost
WEBAUTHN_ORIGIN=http://localhost:8080
```

Generate a Fernet key:

```powershell
cd D:\ISense-Local\ISense\Bis_model3\backend
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Copy the generated value into `ISENSE_MFA_ENCRYPTION_KEY`. Keep it backed up securely. Losing or changing this key makes enrolled TOTP secrets undecryptable; users will need account recovery and MFA re-enrolment. In production, use a secrets manager and HTTPS. Configure `WEBAUTHN_RP_ID` as the domain name and `WEBAUTHN_ORIGIN` as the exact browser origin (scheme, hostname and port).

## Local deployment steps

For a local Docker Compose deployment, first add the generated key and WebAuthn origin to `Bis_model3/.env`, then run from `Bis_model3`:

```powershell
docker compose build backend frontend
docker compose up -d postgres
docker compose run --rm backend alembic upgrade head
docker compose up -d
```

This applies the schema migration before the application containers begin serving requests.

For a non-Docker backend, run from the backend directory:

```powershell
python -m pip install -r requirements.txt
alembic upgrade head
```

Then restart the backend and frontend. Existing sessions are intentionally revoked by migration 0008, so users must sign in again. The new migrations are:
- `0007_trusted_devices`
- `0008_account_security`
- `0009_passkeys`

Do not run these migrations against production without a reviewed backup and deployment plan.

## Validation status

- Focused unit tests were added for RFC-compatible TOTP verification, TOTP secret encryption and one-time recovery codes, plus trusted-device registration/recognition.
- A GitHub Actions workflow was added to run those tests and the frontend production build.
- PostgreSQL migration/integration tests and the complete backend suite still need execution.
- WebAuthn browser testing is required on the target local origin, including Windows Hello / platform passkeys and a security key where available.
- The branch is not merged or deployed.

## Security limitations and next checks

1. Device recognition is not a hardware attestation or proof of device identity.
2. Automatic delayed recovery for users who lose both their authenticator and all recovery codes is not implemented; use support-assisted identity verification.
3. Security notifications depend on the existing notification provider configuration and user preferences.
4. The existing Stage 2.17 database runtime-role cutover and broader `get_db()` tenant-isolation work remain open. This Stage 2.18 work does not resolve those platform-wide RLS findings.
5. Production WebAuthn requires an exact HTTPS origin and stable RP ID.
6. No production deployment, migration execution or merge was performed by this change.
