# Production Security Review — 30 November 2026

## Scope and disposition

This review is based on the repository's current `main` branch source. It is a **blocker assessment, not a claim that the application is production-hardened**. No production deployment, database migration, or merge is authorised by this document.

The Instabox working tree was reported to contain substantial uncommitted backend, frontend, test, and production-storage changes. Those changes are not represented by this GitHub branch. Reconcile and review that work before treating this review as a patch plan.

## Critical findings in the reviewed GitHub source

### 1. Authentication can be forged through request headers

`get_current_auth_user()` accepts `X-User-Id` and `X-User-Email` as identity without verifying a credential. Any client able to reach the API can claim another user's identity. Remove these trust paths from production. If a trusted reverse proxy is intended to assert identity, authenticate the proxy and strip client-supplied identity headers at the edge.

### 2. Bearer token validation is not cryptographic

The dependency accepts a token from the in-memory/session map, but also parses tokens beginning with `isense_jwt_` and extracts a user ID from the token string. This is not signature verification and permits forged identities. Replace with signed, expiring tokens or opaque high-entropy random session tokens stored server-side; revoke sessions on password changes and logout.

### 3. Empty password hashes authenticate

`verify_password()` returns `True` when the stored hash is empty. This must fail closed. Accounts without a valid password credential must use a separate, verified recovery or invitation flow.

### 4. Password storage uses a hard-coded deterministic SHA-256 salt

The source contains a fixed salt and unsalted-fast-hash construction. Migrate to Argon2id (or an appropriately configured bcrypt/PBKDF2 implementation) with per-password salts. Support legacy verification only as a one-time migration path, and never silently replace missing hashes with a known default password.

### 5. WebSocket endpoint accepts unauthenticated connections

`/ws/live` accepts every connection and broadcasts through a shared broadcaster. Authenticate the WebSocket before accepting it, scope events to authorised users/tenants, and reject unauthenticated clients. Do not assume frontend authentication alone protects the endpoint.

### 6. CORS allows every origin with credentials

The middleware combines `allow_origins=["*"]` and `allow_credentials=True`. Configure an explicit production origin allowlist and keep development origins separate. CORS is not an authentication control.

### 7. Production state loading seeds demo users and falls back to defaults

`load_state()` injects default demo users into an existing database, assigns a known demo password hash to users missing a hash, and falls back to demo defaults if loading fails. Production must never seed demo identities or continue with defaults after a missing/corrupt database. Fail startup closed, preserve the database, and require an explicit one-time migration with a verified backup.

### 8. Persistence errors are swallowed

`save_state()` catches exceptions and only logs them. Callers can return success even when the data was not persisted. Use atomic writes (temporary file, flush/fsync, replace), surface persistence failures to callers, and test rollback/consistency for multi-record mutations.

## Required validation before deployment

- Confirm the exact source revision deployed to Instabox and reconcile its uncommitted changes before any checkout/reset/rebuild.
- Add regression tests for forged headers, forged/expired/revoked tokens, empty password hashes, demo-account isolation, WebSocket authentication and event ownership, and persistence failures.
- Verify the production JWT/session secret is supplied via secret management, is sufficiently random, and is not committed or logged.
- Verify CORS against the real production frontend origin(s).
- Verify database backup/restore and migration against a copy of production data; preserve all existing users, applications, documents, activities, and sessions as required by the migration plan.
- Build the exact candidate image, confirm required ML dependencies are installed, run the full backend/frontend test suites, and smoke-test in staging.
- Repair and test the deployment workflow independently. Do not run a deployment while the Instabox worktree has uncommitted changes or while the deployment script can overwrite untracked work.

## Explicit non-goals

This review does not change authentication, user records, sessions, database files, frontend behaviour, or deployment configuration. Those changes need to be implemented against the reconciled current source and validated with tests; applying a partial patch to an older GitHub snapshot could lock out users or damage live data.
