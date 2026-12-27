"""
ISense BIS Certification Assistance — Unified Registration & Multi-Channel OTP Store

Implements:
- `pending_registrations` SQLite model with partial UNIQUE indexes on active pending email & E.164 phone
- Separate `otp_challenges` table supporting EMAIL_VERIFICATION, WHATSAPP_VERIFICATION, PASSWORD_RESET
- Salted PBKDF2-SHA256 OTP hashing (100,000 iterations) & constant-time comparison
- 10-minute OTP expiry, 5-attempt lockout, 60-second resend cooldown, burst & daily rate limits
- HMAC-signed registration session tokens preventing cross-user session tampering
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from db.database import get_database_url, get_db
from db.models import AccountTombstone, OtpChallenge, PendingRegistration, RateLimitEvent
from security import get_jwt_secret, hash_password, verify_password
from whatsapp_linking import mask_e164_phone, normalize_e164_phone

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
PENDING_REG_TTL_SECONDS = 1800  # 30 minutes
OTP_TTL_SECONDS = 600           # 10 minutes
OTP_MAX_ATTEMPTS = 5
RESEND_COOLDOWN_SECONDS = 60
BURST_WINDOW_SECONDS = 900      # 15 minutes
BURST_MAX_REQUESTS = 5
DAILY_WINDOW_SECONDS = 86400    # 24 hours
DAILY_MAX_REQUESTS = 15
PBKDF2_ITERATIONS = 100_000

VALID_OTP_PURPOSES = {"EMAIL_VERIFICATION", "WHATSAPP_VERIFICATION", "PASSWORD_RESET"}


class RegistrationError(Exception):
    def __init__(self, message: str, status_code: int = 400, extra: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.extra = extra or {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_email(raw_email: str) -> str:
    email = (raw_email or "").strip().lower()
    if not email or len(email) > 254 or not EMAIL_REGEX.match(email):
        raise RegistrationError("Enter a valid email address.", 422)
    return email


def mask_email(email: str) -> str:
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "*"
    else:
        masked_local = local[:2] + "*" * max(2, len(local) - 2)
    return f"{masked_local}@{domain}"


def _hash_otp(otp: str, salt_hex: Optional[str] = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", otp.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{salt.hex()}${dk.hex()}"


def _verify_otp_hash(submitted_otp: str, stored_hash: str) -> bool:
    try:
        salt_hex, _ = stored_hash.split("$", 1)
    except ValueError:
        return False
    candidate = _hash_otp(submitted_otp, salt_hex=salt_hex)
    return hmac.compare_digest(candidate, stored_hash)


def sign_registration_token(registration_id: str) -> str:
    secret = get_jwt_secret().encode("utf-8")
    sig = hmac.new(secret, f"reg:{registration_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{registration_id}.{sig}"


def verify_registration_token(token: str, registration_id: str) -> bool:
    if not token or not registration_id or "." not in token:
        return False
    tok_reg_id, tok_sig = token.split(".", 1)
    if not hmac.compare_digest(tok_reg_id, registration_id):
        return False
    expected = sign_registration_token(registration_id).split(".", 1)[1]
    return hmac.compare_digest(tok_sig, expected)


class RegistrationStore:
    """SQLite-backed store for pending registrations and multi-channel OTP challenges."""

    def __init__(self, db_path: Optional[str] = None):
        self._explicit_db_path = db_path
        self._deleted_user_ids: set[str] = set()
        if self._pg_enabled():
            self.db_path = ""
            self._load_deleted_tombstones()
            return

        if db_path is None:
            env_path = os.getenv("ISENSE_REGISTRATION_DB")
            if env_path:
                db_path = os.path.abspath(env_path)
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))
                storage_dir = os.path.join(base_dir, "storage")
                os.makedirs(storage_dir, exist_ok=True)
                db_path = os.path.join(storage_dir, "registration.sqlite3")
        else:
            db_path = os.path.abspath(db_path)

        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self._init_schema()
        self._load_deleted_tombstones()

    def _pg_enabled(self) -> bool:
        return bool(get_database_url()) and self._explicit_db_path is None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        # Use DELETE journal mode (rollback journal) instead of WAL to avoid -shm mmap SIGBUS on Docker bind mounts
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_registrations (
                    registration_id TEXT PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    company_name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    normalised_phone_number TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    email_verified INTEGER NOT NULL DEFAULT 0,
                    whatsapp_verified INTEGER NOT NULL DEFAULT 0,
                    registration_status TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_reg_email
                ON pending_registrations(email)
                WHERE registration_status = 'pending'
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_reg_phone
                ON pending_registrations(normalised_phone_number)
                WHERE registration_status = 'pending'
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS otp_challenges (
                    id TEXT PRIMARY KEY,
                    registration_id TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    target TEXT NOT NULL,
                    otp_hash TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    consumed INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_otp_lookup
                ON otp_challenges(registration_id, purpose, consumed, created_at)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS otp_rate_limits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_otp_rate_scope
                ON otp_rate_limits(scope_key, created_at)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS account_deletions (
                    deletion_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    email TEXT,
                    phone_number TEXT,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """
            )
        finally:
            conn.close()

    def _expire_stale_pending_pg(self, db, now: float) -> None:
        now_iso = _utc_now_iso()
        db.query(PendingRegistration).filter(
            PendingRegistration.registration_status == "pending",
            PendingRegistration.expires_at <= now,
        ).update(
            {"registration_status": "expired", "updated_at": now_iso},
            synchronize_session=False,
        )

    @staticmethod
    def _format_pg_status(row: PendingRegistration) -> Dict[str, Any]:
        return {
            "registrationId": row.registration_id,
            "fullName": row.full_name,
            "companyName": row.company_name,
            "maskedEmail": mask_email(row.email),
            "maskedPhone": mask_e164_phone(row.normalised_phone_number),
            "emailVerified": bool(row.email_verified),
            "whatsappVerified": bool(row.whatsapp_verified),
            "registrationStatus": row.registration_status,
            "expiresAt": row.expires_at,
        }

    @staticmethod
    def _pg_pending_to_dict(row: PendingRegistration) -> Dict[str, Any]:
        return {
            "registration_id": row.registration_id,
            "full_name": row.full_name,
            "company_name": row.company_name,
            "email": row.email,
            "normalised_phone_number": row.normalised_phone_number,
            "password_hash": row.password_hash,
            "email_verified": int(bool(row.email_verified)),
            "whatsapp_verified": int(bool(row.whatsapp_verified)),
            "registration_status": row.registration_status,
            "expires_at": row.expires_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def _expire_stale_pending(self, conn: sqlite3.Connection, now: float) -> None:
        now_iso = _utc_now_iso()
        conn.execute(
            """
            UPDATE pending_registrations
            SET registration_status = 'expired', updated_at = ?
            WHERE registration_status = 'pending' AND expires_at <= ?
            """,
            (now_iso, now),
        )

    @staticmethod
    def _format_status(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "registrationId": row["registration_id"],
            "fullName": row["full_name"],
            "companyName": row["company_name"],
            "maskedEmail": mask_email(row["email"]),
            "maskedPhone": mask_e164_phone(row["normalised_phone_number"]),
            "emailVerified": bool(row["email_verified"]),
            "whatsappVerified": bool(row["whatsapp_verified"]),
            "registrationStatus": row["registration_status"],
            "expiresAt": row["expires_at"],
        }

    def get_pending_by_email(self, raw_email: str) -> Optional[Dict[str, Any]]:
        """Return active pending registration details (including password_hash) for an email, if any."""
        try:
            email = normalize_email(raw_email)
        except RegistrationError:
            return None
        now = time.time()
        if self._pg_enabled():
            with get_db() as db:
                self._expire_stale_pending_pg(db, now)
                row = (
                    db.query(PendingRegistration)
                    .filter(
                        PendingRegistration.email == email,
                        PendingRegistration.registration_status == "pending",
                    )
                    .first()
                )
                if not row:
                    return None
                return {
                    "registration_id": row.registration_id,
                    "email": row.email,
                    "password_hash": row.password_hash,
                    "email_verified": bool(row.email_verified),
                    "whatsapp_verified": bool(row.whatsapp_verified),
                }
        conn = self._connect()
        try:
            self._expire_stale_pending(conn, now)
            row = conn.execute(
                "SELECT registration_id, email, password_hash, email_verified, whatsapp_verified "
                "FROM pending_registrations WHERE email = ? AND registration_status = 'pending' LIMIT 1",
                (email,),
            ).fetchone()
            if not row:
                return None
            return {
                "registration_id": row["registration_id"],
                "email": row["email"],
                "password_hash": row["password_hash"],
                "email_verified": bool(row["email_verified"]),
                "whatsapp_verified": bool(row["whatsapp_verified"]),
            }
        finally:
            conn.close()

    def initiate_registration(
        self,
        full_name: str,
        company_name: str,
        raw_email: str,
        raw_phone: str,
        password: str,
    ) -> Dict[str, Any]:
        clean_name = (full_name or "").strip()
        clean_company = (company_name or "").strip()
        if not clean_name:
            raise RegistrationError("Full name is required.", 422)
        if not clean_company:
            raise RegistrationError("Company / manufacturer name is required.", 422)
        if len(password or "") < 8 or len(password or "") > 128:
            raise RegistrationError("Password must contain between 8 and 128 characters.", 422)

        email = normalize_email(raw_email)
        e164_phone = normalize_e164_phone(raw_phone)
        pw_hash = hash_password(password)

        now = time.time()
        now_iso = _utc_now_iso()
        reg_id = f"reg-{uuid.uuid4().hex[:16]}"

        if self._pg_enabled():
            with get_db() as db:
                db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                    {"k": f"reg_email:{email}"},
                )
                db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                    {"k": f"reg_phone:{e164_phone}"},
                )
                self._expire_stale_pending_pg(db, now)

                dup_email = (
                    db.query(PendingRegistration)
                    .filter(
                        PendingRegistration.email == email,
                        PendingRegistration.registration_status == "pending",
                    )
                    .first()
                )
                if dup_email:
                    if verify_password(password, dup_email.password_hash):
                        if dup_email.normalised_phone_number != e164_phone and (not dup_email.email_verified and not dup_email.whatsapp_verified):
                            other_phone = (
                                db.query(PendingRegistration.registration_id)
                                .filter(
                                    PendingRegistration.normalised_phone_number == e164_phone,
                                    PendingRegistration.registration_status == "pending",
                                    PendingRegistration.registration_id != dup_email.registration_id,
                                )
                                .first()
                            )
                            if other_phone:
                                raise RegistrationError(
                                    "A verification session for this WhatsApp number is already in progress.",
                                    409,
                                )
                            dup_email.normalised_phone_number = e164_phone
                        dup_email.full_name = clean_name
                        dup_email.company_name = clean_company
                        dup_email.expires_at = now + PENDING_REG_TTL_SECONDS
                        dup_email.updated_at = now_iso
                        db.flush()
                        resumed = self._format_pg_status(dup_email)
                        resumed["registrationToken"] = sign_registration_token(dup_email.registration_id)
                        resumed["resumed"] = True
                        return resumed
                    raise RegistrationError(
                        "A verification session for this email is already in progress. Complete verification or wait for it to expire.",
                        409,
                    )

                dup_phone = (
                    db.query(PendingRegistration.registration_id)
                    .filter(
                        PendingRegistration.normalised_phone_number == e164_phone,
                        PendingRegistration.registration_status == "pending",
                    )
                    .first()
                )
                if dup_phone:
                    raise RegistrationError(
                        "A verification session for this WhatsApp number is already in progress.",
                        409,
                    )

                row = PendingRegistration(
                    registration_id=reg_id,
                    full_name=clean_name,
                    company_name=clean_company,
                    email=email,
                    normalised_phone_number=e164_phone,
                    password_hash=pw_hash,
                    email_verified=False,
                    whatsapp_verified=False,
                    registration_status="pending",
                    expires_at=now + PENDING_REG_TTL_SECONDS,
                    created_at=now_iso,
                    updated_at=now_iso,
                )
                try:
                    db.add(row)
                    db.flush()
                except IntegrityError:
                    raise RegistrationError(
                        "A pending registration already exists for this email or WhatsApp number.",
                        409,
                    )
                result = self._format_pg_status(row)
                result["registrationToken"] = sign_registration_token(reg_id)
                return result

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._expire_stale_pending(conn, now)

            # Check if an active pending registration already claims this email or phone
            dup_email = conn.execute(
                "SELECT * FROM pending_registrations WHERE email = ? AND registration_status = 'pending' LIMIT 1",
                (email,),
            ).fetchone()
            if dup_email:
                if verify_password(password, dup_email["password_hash"]):
                    new_phone = dup_email["normalised_phone_number"]
                    if new_phone != e164_phone and (not dup_email["email_verified"] and not dup_email["whatsapp_verified"]):
                        other_phone = conn.execute(
                            "SELECT registration_id FROM pending_registrations WHERE normalised_phone_number = ? AND registration_status = 'pending' AND registration_id != ? LIMIT 1",
                            (e164_phone, dup_email["registration_id"]),
                        ).fetchone()
                        if other_phone:
                            conn.execute("ROLLBACK")
                            raise RegistrationError(
                                "A verification session for this WhatsApp number is already in progress.",
                                409,
                            )
                        new_phone = e164_phone
                    conn.execute(
                        "UPDATE pending_registrations SET full_name = ?, company_name = ?, normalised_phone_number = ?, expires_at = ?, updated_at = ? WHERE registration_id = ?",
                        (clean_name, clean_company, new_phone, now + PENDING_REG_TTL_SECONDS, now_iso, dup_email["registration_id"]),
                    )
                    conn.execute("COMMIT")
                    resumed_row = conn.execute(
                        "SELECT * FROM pending_registrations WHERE registration_id = ?",
                        (dup_email["registration_id"],),
                    ).fetchone()
                    resumed = self._format_status(resumed_row)
                    resumed["registrationToken"] = sign_registration_token(dup_email["registration_id"])
                    resumed["resumed"] = True
                    return resumed
                conn.execute("ROLLBACK")
                raise RegistrationError(
                    "A verification session for this email is already in progress. Complete verification or wait for it to expire.",
                    409,
                )

            dup_phone = conn.execute(
                "SELECT registration_id FROM pending_registrations WHERE normalised_phone_number = ? AND registration_status = 'pending' LIMIT 1",
                (e164_phone,),
            ).fetchone()
            if dup_phone:
                conn.execute("ROLLBACK")
                raise RegistrationError(
                    "A verification session for this WhatsApp number is already in progress.",
                    409,
                )

            try:
                conn.execute(
                    """
                    INSERT INTO pending_registrations (
                        registration_id, full_name, company_name, email,
                        normalised_phone_number, password_hash,
                        email_verified, whatsapp_verified, registration_status,
                        expires_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 'pending', ?, ?, ?)
                    """,
                    (
                        reg_id,
                        clean_name,
                        clean_company,
                        email,
                        e164_phone,
                        pw_hash,
                        now + PENDING_REG_TTL_SECONDS,
                        now_iso,
                        now_iso,
                    ),
                )
                conn.execute("COMMIT")
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK")
                raise RegistrationError(
                    "A pending registration already exists for this email or WhatsApp number.",
                    409,
                )

            row = conn.execute(
                "SELECT * FROM pending_registrations WHERE registration_id = ?",
                (reg_id,),
            ).fetchone()
            result = self._format_status(row)
            result["registrationToken"] = sign_registration_token(reg_id)
            return result
        except RegistrationError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _get_active_pending_pg(
        self, db, registration_id: str, now: float, for_update: bool = False
    ) -> PendingRegistration:
        self._expire_stale_pending_pg(db, now)
        query = db.query(PendingRegistration).filter(PendingRegistration.registration_id == registration_id)
        if for_update:
            query = query.with_for_update()
        row = query.first()
        if not row:
            raise RegistrationError("Registration session not found.", 404)
        if row.registration_status == "expired":
            raise RegistrationError(
                "Registration session has expired. Please start registration again.",
                410,
            )
        if row.registration_status == "completed":
            raise RegistrationError("Registration is already completed. Please log in.", 409)
        if row.registration_status != "pending":
            raise RegistrationError("Registration session is no longer active.", 400)
        return row

    def _get_active_pending(
        self, conn: sqlite3.Connection, registration_id: str, now: float
    ) -> sqlite3.Row:
        self._expire_stale_pending(conn, now)
        row = conn.execute(
            "SELECT * FROM pending_registrations WHERE registration_id = ?",
            (registration_id,),
        ).fetchone()
        if not row:
            raise RegistrationError("Registration session not found.", 404)
        if row["registration_status"] == "expired":
            raise RegistrationError(
                "Registration session has expired. Please start registration again.",
                410,
            )
        if row["registration_status"] == "completed":
            raise RegistrationError("Registration is already completed. Please log in.", 409)
        if row["registration_status"] != "pending":
            raise RegistrationError("Registration session is no longer active.", 400)
        return row

    def get_status(self, registration_id: str) -> Dict[str, Any]:
        now = time.time()
        if self._pg_enabled():
            with get_db() as db:
                self._expire_stale_pending_pg(db, now)
                row = (
                    db.query(PendingRegistration)
                    .filter(PendingRegistration.registration_id == registration_id)
                    .first()
                )
                if not row:
                    raise RegistrationError("Registration session not found.", 404)
                return self._format_pg_status(row)

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._expire_stale_pending(conn, now)
            row = conn.execute(
                "SELECT * FROM pending_registrations WHERE registration_id = ?",
                (registration_id,),
            ).fetchone()
            conn.execute("COMMIT")
            if not row:
                raise RegistrationError("Registration session not found.", 404)
            return self._format_status(row)
        finally:
            conn.close()

    def update_contact_before_verification(
        self,
        registration_id: str,
        new_email: Optional[str] = None,
        new_phone: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = time.time()
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                row = self._get_active_pending_pg(db, registration_id, now, for_update=True)

                if new_email is not None:
                    norm_e = normalize_email(new_email)
                    if norm_e != row.email:
                        dup = (
                            db.query(PendingRegistration.registration_id)
                            .filter(
                                PendingRegistration.email == norm_e,
                                PendingRegistration.registration_status == "pending",
                                PendingRegistration.registration_id != registration_id,
                            )
                            .first()
                        )
                        if dup:
                            raise RegistrationError("Email is already claimed by another pending registration.", 409)
                        row.email = norm_e
                        row.email_verified = False
                        row.updated_at = now_iso
                        db.query(OtpChallenge).filter(
                            OtpChallenge.registration_id == registration_id,
                            OtpChallenge.purpose == "EMAIL_VERIFICATION",
                            OtpChallenge.consumed.is_(False),
                        ).update({"consumed": True}, synchronize_session=False)

                if new_phone is not None:
                    norm_p = normalize_e164_phone(new_phone)
                    if norm_p != row.normalised_phone_number:
                        dup_p = (
                            db.query(PendingRegistration.registration_id)
                            .filter(
                                PendingRegistration.normalised_phone_number == norm_p,
                                PendingRegistration.registration_status == "pending",
                                PendingRegistration.registration_id != registration_id,
                            )
                            .first()
                        )
                        if dup_p:
                            raise RegistrationError("WhatsApp number is already claimed by another pending registration.", 409)
                        row.normalised_phone_number = norm_p
                        row.whatsapp_verified = False
                        row.updated_at = now_iso
                        db.query(OtpChallenge).filter(
                            OtpChallenge.registration_id == registration_id,
                            OtpChallenge.purpose == "WHATSAPP_VERIFICATION",
                            OtpChallenge.consumed.is_(False),
                        ).update({"consumed": True}, synchronize_session=False)

                db.flush()
                return self._format_pg_status(row)

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = self._get_active_pending(conn, registration_id, now)

            if new_email is not None:
                norm_e = normalize_email(new_email)
                if norm_e != row["email"]:
                    dup = conn.execute(
                        "SELECT registration_id FROM pending_registrations WHERE email = ? AND registration_status = 'pending' AND registration_id != ?",
                        (norm_e, registration_id),
                    ).fetchone()
                    if dup:
                        conn.execute("ROLLBACK")
                        raise RegistrationError("Email is already claimed by another pending registration.", 409)
                    conn.execute(
                        "UPDATE pending_registrations SET email = ?, email_verified = 0, updated_at = ? WHERE registration_id = ?",
                        (norm_e, now_iso, registration_id),
                    )
                    conn.execute(
                        "UPDATE otp_challenges SET consumed = 1 WHERE registration_id = ? AND purpose = 'EMAIL_VERIFICATION' AND consumed = 0",
                        (registration_id,),
                    )

            if new_phone is not None:
                norm_p = normalize_e164_phone(new_phone)
                if norm_p != row["normalised_phone_number"]:
                    dup_p = conn.execute(
                        "SELECT registration_id FROM pending_registrations WHERE normalised_phone_number = ? AND registration_status = 'pending' AND registration_id != ?",
                        (norm_p, registration_id),
                    ).fetchone()
                    if dup_p:
                        conn.execute("ROLLBACK")
                        raise RegistrationError("WhatsApp number is already claimed by another pending registration.", 409)
                    conn.execute(
                        "UPDATE pending_registrations SET normalised_phone_number = ?, whatsapp_verified = 0, updated_at = ? WHERE registration_id = ?",
                        (norm_p, now_iso, registration_id),
                    )
                    conn.execute(
                        "UPDATE otp_challenges SET consumed = 1 WHERE registration_id = ? AND purpose = 'WHATSAPP_VERIFICATION' AND consumed = 0",
                        (registration_id,),
                    )

            conn.execute("COMMIT")
            updated = conn.execute(
                "SELECT * FROM pending_registrations WHERE registration_id = ?",
                (registration_id,),
            ).fetchone()
            return self._format_status(updated)
        except RegistrationError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def issue_otp(self, registration_id: str, purpose: str) -> Dict[str, Any]:
        if purpose not in VALID_OTP_PURPOSES:
            raise RegistrationError("Invalid OTP purpose.", 400)

        now = time.time()
        now_dt = datetime.now(timezone.utc)
        if self._pg_enabled():
            with get_db() as db:
                row = self._get_active_pending_pg(db, registration_id, now, for_update=True)

                if purpose == "EMAIL_VERIFICATION" and row.email_verified:
                    raise RegistrationError("Email is already verified for this registration.", 409)
                if purpose == "WHATSAPP_VERIFICATION":
                    if not row.email_verified:
                        raise RegistrationError("Please verify your email address before requesting a WhatsApp OTP.", 400)
                    if row.whatsapp_verified:
                        raise RegistrationError("WhatsApp number is already verified for this registration.", 409)

                target = row.email if purpose == "EMAIL_VERIFICATION" else row.normalised_phone_number
                target_kind = "email" if purpose == "EMAIL_VERIFICATION" else "phone"
                scopes = [
                    f"reg:{registration_id}:{purpose}",
                    f"{target_kind}:{target}",
                ]

                db.query(RateLimitEvent).filter(
                    RateLimitEvent.scope == "otp",
                    RateLimitEvent.created_at < now_dt - timedelta(seconds=DAILY_WINDOW_SECONDS),
                ).delete(synchronize_session=False)

                for scope_key in scopes:
                    latest = (
                        db.query(RateLimitEvent.created_at)
                        .filter(RateLimitEvent.scope == "otp", RateLimitEvent.scope_key == scope_key)
                        .order_by(RateLimitEvent.created_at.desc())
                        .first()
                    )
                    if latest:
                        latest_dt = latest[0] if latest[0].tzinfo else latest[0].replace(tzinfo=timezone.utc)
                        elapsed = (now_dt - latest_dt).total_seconds()
                        if elapsed < RESEND_COOLDOWN_SECONDS:
                            wait_s = int(RESEND_COOLDOWN_SECONDS - elapsed) + 1
                            raise RegistrationError(
                                f"Please wait {wait_s} seconds before requesting another verification code.",
                                429,
                                extra={"retryAfterSeconds": wait_s},
                            )

                    burst_cnt = (
                        db.query(RateLimitEvent)
                        .filter(
                            RateLimitEvent.scope == "otp",
                            RateLimitEvent.scope_key == scope_key,
                            RateLimitEvent.created_at >= now_dt - timedelta(seconds=BURST_WINDOW_SECONDS),
                        )
                        .count()
                    )
                    if burst_cnt >= BURST_MAX_REQUESTS:
                        raise RegistrationError(
                            "Too many verification code requests. Please try again in 15 minutes.",
                            429,
                        )

                    daily_cnt = (
                        db.query(RateLimitEvent)
                        .filter(
                            RateLimitEvent.scope == "otp",
                            RateLimitEvent.scope_key == scope_key,
                            RateLimitEvent.created_at >= now_dt - timedelta(seconds=DAILY_WINDOW_SECONDS),
                        )
                        .count()
                    )
                    if daily_cnt >= DAILY_MAX_REQUESTS:
                        raise RegistrationError(
                            "Daily verification code limit reached. Please try again tomorrow.",
                            429,
                        )

                db.query(OtpChallenge).filter(
                    OtpChallenge.registration_id == registration_id,
                    OtpChallenge.purpose == purpose,
                    OtpChallenge.consumed.is_(False),
                ).update({"consumed": True}, synchronize_session=False)

                otp = f"{secrets.randbelow(900000) + 100000}"
                otp_hash = _hash_otp(otp)
                challenge_id = f"otp-{uuid.uuid4().hex[:12]}"

                db.add(
                    OtpChallenge(
                        id=challenge_id,
                        registration_id=registration_id,
                        purpose=purpose,
                        target=target,
                        otp_hash=otp_hash,
                        expires_at=now + OTP_TTL_SECONDS,
                        attempts=0,
                        max_attempts=OTP_MAX_ATTEMPTS,
                        consumed=False,
                        created_at=now,
                    )
                )
                for scope_key in scopes:
                    db.add(RateLimitEvent(scope="otp", scope_key=scope_key, created_at=now_dt))

                return {
                    "challengeId": challenge_id,
                    "target": target,
                    "maskedTarget": mask_email(target) if purpose == "EMAIL_VERIFICATION" else mask_e164_phone(target),
                    "otp": otp,
                    "expiresInSeconds": OTP_TTL_SECONDS,
                    "cooldownSeconds": RESEND_COOLDOWN_SECONDS,
                    "issuedAt": now_dt.timestamp(),
                }

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = self._get_active_pending(conn, registration_id, now)

            if purpose == "EMAIL_VERIFICATION" and row["email_verified"]:
                conn.execute("ROLLBACK")
                raise RegistrationError("Email is already verified for this registration.", 409)
            if purpose == "WHATSAPP_VERIFICATION":
                if not row["email_verified"]:
                    conn.execute("ROLLBACK")
                    raise RegistrationError("Please verify your email address before requesting a WhatsApp OTP.", 400)
                if row["whatsapp_verified"]:
                    conn.execute("ROLLBACK")
                    raise RegistrationError("WhatsApp number is already verified for this registration.", 409)

            target = row["email"] if purpose == "EMAIL_VERIFICATION" else row["normalised_phone_number"]
            target_kind = "email" if purpose == "EMAIL_VERIFICATION" else "phone"
            scopes = [
                f"reg:{registration_id}:{purpose}",
                f"{target_kind}:{target}",
            ]

            # Prune expired rate-limit entries (> 24h)
            conn.execute("DELETE FROM otp_rate_limits WHERE created_at < ?", (now - DAILY_WINDOW_SECONDS,))

            for scope in scopes:
                latest = conn.execute(
                    "SELECT created_at FROM otp_rate_limits WHERE scope_key = ? ORDER BY created_at DESC LIMIT 1",
                    (scope,),
                ).fetchone()
                if latest and (now - float(latest["created_at"])) < RESEND_COOLDOWN_SECONDS:
                    wait_s = int(RESEND_COOLDOWN_SECONDS - (now - float(latest["created_at"]))) + 1
                    conn.execute("ROLLBACK")
                    raise RegistrationError(
                        f"Please wait {wait_s} seconds before requesting another verification code.",
                        429,
                        extra={"retryAfterSeconds": wait_s},
                    )

                burst_cnt = conn.execute(
                    "SELECT COUNT(*) FROM otp_rate_limits WHERE scope_key = ? AND created_at >= ?",
                    (scope, now - BURST_WINDOW_SECONDS),
                ).fetchone()[0]
                if burst_cnt >= BURST_MAX_REQUESTS:
                    conn.execute("ROLLBACK")
                    raise RegistrationError(
                        "Too many verification code requests. Please try again in 15 minutes.",
                        429,
                    )

                daily_cnt = conn.execute(
                    "SELECT COUNT(*) FROM otp_rate_limits WHERE scope_key = ? AND created_at >= ?",
                    (scope, now - DAILY_WINDOW_SECONDS),
                ).fetchone()[0]
                if daily_cnt >= DAILY_MAX_REQUESTS:
                    conn.execute("ROLLBACK")
                    raise RegistrationError(
                        "Daily verification code limit reached. Please try again tomorrow.",
                        429,
                    )

            # Invalidate prior unconsumed challenges for this registration + purpose
            conn.execute(
                "UPDATE otp_challenges SET consumed = 1 WHERE registration_id = ? AND purpose = ? AND consumed = 0",
                (registration_id, purpose),
            )

            otp = f"{secrets.randbelow(900000) + 100000}"
            otp_hash = _hash_otp(otp)
            challenge_id = f"otp-{uuid.uuid4().hex[:12]}"

            conn.execute(
                """
                INSERT INTO otp_challenges
                (id, registration_id, purpose, target, otp_hash, expires_at, attempts, max_attempts, consumed, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0, ?)
                """,
                (challenge_id, registration_id, purpose, target, otp_hash, now + OTP_TTL_SECONDS, OTP_MAX_ATTEMPTS, now),
            )

            for scope in scopes:
                conn.execute(
                    "INSERT INTO otp_rate_limits (scope_key, created_at) VALUES (?, ?)",
                    (scope, now),
                )

            conn.execute("COMMIT")
            return {
                "challengeId": challenge_id,
                "target": target,
                "maskedTarget": mask_email(target) if purpose == "EMAIL_VERIFICATION" else mask_e164_phone(target),
                "otp": otp,
                "expiresInSeconds": OTP_TTL_SECONDS,
                "cooldownSeconds": RESEND_COOLDOWN_SECONDS,
                "issuedAt": now,
            }
        except RegistrationError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def rollback_otp(self, challenge_id: str, issued_at: float) -> None:
        """Roll back challenge and rate-limit record if outbound provider delivery fails."""
        if self._pg_enabled():
            target_dt = datetime.fromtimestamp(issued_at, tz=timezone.utc)
            with get_db() as db:
                db.query(OtpChallenge).filter(OtpChallenge.id == challenge_id).update(
                    {"consumed": True}, synchronize_session=False
                )
                db.query(RateLimitEvent).filter(
                    RateLimitEvent.scope == "otp",
                    RateLimitEvent.created_at >= target_dt - timedelta(milliseconds=5),
                    RateLimitEvent.created_at <= target_dt + timedelta(milliseconds=5),
                ).delete(synchronize_session=False)
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (challenge_id,))
            conn.execute("DELETE FROM otp_rate_limits WHERE created_at = ?", (issued_at,))
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        finally:
            conn.close()

    def verify_otp(self, registration_id: str, purpose: str, submitted_otp: str) -> Dict[str, Any]:
        if purpose not in VALID_OTP_PURPOSES:
            raise RegistrationError("Invalid OTP purpose.", 400)
        clean_otp = re.sub(r"\s+", "", (submitted_otp or "").strip())
        if not re.match(r"^\d{6}$", clean_otp):
            raise RegistrationError("Enter the 6-digit verification code.", 422)

        now = time.time()
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            error_to_raise: Optional[RegistrationError] = None
            result: Optional[Dict[str, Any]] = None
            with get_db() as db:
                row = self._get_active_pending_pg(db, registration_id, now, for_update=True)
                challenge = (
                    db.query(OtpChallenge)
                    .filter(
                        OtpChallenge.registration_id == registration_id,
                        OtpChallenge.purpose == purpose,
                        OtpChallenge.consumed.is_(False),
                    )
                    .order_by(OtpChallenge.created_at.desc())
                    .with_for_update()
                    .first()
                )
                if not challenge:
                    raise RegistrationError(
                        "No active verification code found. Please request a new code.",
                        400,
                    )

                if now > float(challenge.expires_at):
                    challenge.consumed = True
                    error_to_raise = RegistrationError(
                        "Verification code has expired. Please request a new code.",
                        400,
                    )
                elif int(challenge.attempts) >= int(challenge.max_attempts):
                    challenge.consumed = True
                    error_to_raise = RegistrationError(
                        "Maximum verification attempts exceeded. Please request a new code.",
                        429,
                    )
                elif not _verify_otp_hash(clean_otp, challenge.otp_hash):
                    new_attempts = int(challenge.attempts) + 1
                    consumed = new_attempts >= int(challenge.max_attempts)
                    challenge.attempts = new_attempts
                    challenge.consumed = consumed
                    if consumed:
                        error_to_raise = RegistrationError(
                            "Invalid verification code. Maximum attempts exceeded; request a new code.",
                            429,
                        )
                    else:
                        error_to_raise = RegistrationError(
                            f"Invalid verification code. {int(challenge.max_attempts) - new_attempts} attempt(s) remaining.",
                            400,
                        )
                else:
                    challenge.consumed = True
                    if purpose == "EMAIL_VERIFICATION":
                        row.email_verified = True
                    else:
                        row.whatsapp_verified = True
                    row.updated_at = now_iso
                    db.flush()
                    result = self._format_pg_status(row)

            if error_to_raise is not None:
                raise error_to_raise
            return result  # type: ignore[return-value]

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._get_active_pending(conn, registration_id, now)

            challenge = conn.execute(
                """
                SELECT * FROM otp_challenges
                WHERE registration_id = ? AND purpose = ? AND consumed = 0
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (registration_id, purpose),
            ).fetchone()
            if not challenge:
                conn.execute("ROLLBACK")
                raise RegistrationError(
                    "No active verification code found. Please request a new code.",
                    400,
                )

            if now > float(challenge["expires_at"]):
                conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (challenge["id"],))
                conn.execute("COMMIT")
                raise RegistrationError(
                    "Verification code has expired. Please request a new code.",
                    400,
                )

            attempts = int(challenge["attempts"])
            max_attempts = int(challenge["max_attempts"])
            if attempts >= max_attempts:
                conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (challenge["id"],))
                conn.execute("COMMIT")
                raise RegistrationError(
                    "Maximum verification attempts exceeded. Please request a new code.",
                    429,
                )

            if not _verify_otp_hash(clean_otp, challenge["otp_hash"]):
                new_attempts = attempts + 1
                consumed = 1 if new_attempts >= max_attempts else 0
                conn.execute(
                    "UPDATE otp_challenges SET attempts = ?, consumed = ? WHERE id = ?",
                    (new_attempts, consumed, challenge["id"]),
                )
                conn.execute("COMMIT")
                if consumed:
                    raise RegistrationError(
                        "Invalid verification code. Maximum attempts exceeded; request a new code.",
                        429,
                    )
                raise RegistrationError(
                    f"Invalid verification code. {max_attempts - new_attempts} attempt(s) remaining.",
                    400,
                )

            # OTP matched — mark consumed (prevents replay) and set verified flag
            conn.execute("UPDATE otp_challenges SET consumed = 1 WHERE id = ?", (challenge["id"],))
            col = "email_verified" if purpose == "EMAIL_VERIFICATION" else "whatsapp_verified"
            conn.execute(
                f"UPDATE pending_registrations SET {col} = 1, updated_at = ? WHERE registration_id = ?",
                (now_iso, registration_id),
            )
            conn.execute("COMMIT")

            updated = conn.execute(
                "SELECT * FROM pending_registrations WHERE registration_id = ?",
                (registration_id,),
            ).fetchone()
            return self._format_status(updated)
        except RegistrationError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def claim_for_completion(self, registration_id: str, allow_recover_activating: bool = False) -> Dict[str, Any]:
        """Verify both OTPs are complete and atomically transition pending -> activating."""
        now = time.time()
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                self._expire_stale_pending_pg(db, now)
                row = (
                    db.query(PendingRegistration)
                    .filter(PendingRegistration.registration_id == registration_id)
                    .with_for_update()
                    .first()
                )
                if not row:
                    raise RegistrationError("Registration session not found.", 404)
                if row.registration_status == "expired":
                    raise RegistrationError("Registration session has expired. Please start registration again.", 410)
                if row.registration_status == "completed":
                    raise RegistrationError("Registration is already completed. Please log in.", 409)
                if row.registration_status == "activating":
                    if not allow_recover_activating:
                        raise RegistrationError("Account activation is already in progress.", 409)
                elif row.registration_status != "pending":
                    raise RegistrationError("Registration session is no longer active.", 400)

                if not row.email_verified:
                    raise RegistrationError("Email verification is required before completing registration.", 400)
                if not row.whatsapp_verified:
                    raise RegistrationError("WhatsApp verification is required before completing registration.", 400)

                row.registration_status = "activating"
                row.updated_at = now_iso
                db.flush()
                return self._pg_pending_to_dict(row)

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._expire_stale_pending(conn, now)
            row = conn.execute(
                "SELECT * FROM pending_registrations WHERE registration_id = ?",
                (registration_id,),
            ).fetchone()
            if not row:
                conn.execute("ROLLBACK")
                raise RegistrationError("Registration session not found.", 404)
            if row["registration_status"] == "expired":
                conn.execute("ROLLBACK")
                raise RegistrationError("Registration session has expired. Please start registration again.", 410)
            if row["registration_status"] == "completed":
                conn.execute("ROLLBACK")
                raise RegistrationError("Registration is already completed. Please log in.", 409)
            if row["registration_status"] == "activating":
                if not allow_recover_activating:
                    conn.execute("ROLLBACK")
                    raise RegistrationError("Account activation is already in progress.", 409)
            elif row["registration_status"] != "pending":
                conn.execute("ROLLBACK")
                raise RegistrationError("Registration session is no longer active.", 400)

            if not row["email_verified"]:
                conn.execute("ROLLBACK")
                raise RegistrationError("Email verification is required before completing registration.", 400)
            if not row["whatsapp_verified"]:
                conn.execute("ROLLBACK")
                raise RegistrationError("WhatsApp verification is required before completing registration.", 400)

            conn.execute(
                "UPDATE pending_registrations SET registration_status = 'activating', updated_at = ? WHERE registration_id = ?",
                (now_iso, registration_id),
            )
            conn.execute("COMMIT")
            return dict(row)
        except RegistrationError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def mark_completed(self, registration_id: str) -> None:
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                db.query(PendingRegistration).filter(
                    PendingRegistration.registration_id == registration_id,
                    PendingRegistration.registration_status == "activating",
                ).update(
                    {"registration_status": "completed", "updated_at": now_iso},
                    synchronize_session=False,
                )
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE pending_registrations SET registration_status = 'completed', updated_at = ? WHERE registration_id = ? AND registration_status = 'activating'",
                (now_iso, registration_id),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def recover_interrupted_activations(self) -> int:
        """Revert any registrations left in 'activating' after a process crash back to 'pending'."""
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                return (
                    db.query(PendingRegistration)
                    .filter(PendingRegistration.registration_status == "activating")
                    .update(
                        {"registration_status": "pending", "updated_at": now_iso},
                        synchronize_session=False,
                    )
                )

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "UPDATE pending_registrations SET registration_status = 'pending', updated_at = ? WHERE registration_status = 'activating'",
                (now_iso,),
            )
            conn.execute("COMMIT")
            return cur.rowcount
        finally:
            conn.close()

    def reopen_pending_on_failure(self, registration_id: str) -> None:
        """Recoverable rollback if user_db persistence or WhatsApp linking fails during completion."""
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                db.query(PendingRegistration).filter(
                    PendingRegistration.registration_id == registration_id,
                    PendingRegistration.registration_status.in_(["activating", "completed"]),
                ).update(
                    {"registration_status": "pending", "updated_at": now_iso},
                    synchronize_session=False,
                )
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE pending_registrations SET registration_status = 'pending', updated_at = ? WHERE registration_id = ? AND registration_status IN ('activating', 'completed')",
                (now_iso, registration_id),
            )
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        finally:
            conn.close()

    def _load_deleted_tombstones(self) -> None:
        if self._pg_enabled():
            with get_db() as db:
                rows = db.query(AccountTombstone.user_id).all()
                self._deleted_user_ids = {r[0] for r in rows if r[0]}
            return

        conn = self._connect()
        try:
            rows = conn.execute("SELECT user_id FROM account_deletions").fetchall()
            self._deleted_user_ids = {r["user_id"] for r in rows if r["user_id"]}
        finally:
            conn.close()

    def is_user_deleted(self, user_id: Optional[str]) -> bool:
        if not user_id:
            return False
        if user_id in self._deleted_user_ids:
            return True
        if self._pg_enabled():
            with get_db() as db:
                row = (
                    db.query(AccountTombstone.user_id)
                    .filter(AccountTombstone.user_id == user_id)
                    .first()
                )
                if row:
                    self._deleted_user_ids.add(user_id)
                    return True
                return False

        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM account_deletions WHERE user_id = ? LIMIT 1",
                (user_id,),
            ).fetchone()
            if row:
                self._deleted_user_ids.add(user_id)
                return True
            return False
        finally:
            conn.close()

    def begin_account_deletion(self, user_id: str, email: Optional[str], phone_number: Optional[str]) -> str:
        """Record an in-progress deletion tombstone for crash recovery and backup-restore safety."""
        deletion_id = f"del-{uuid.uuid4().hex[:12]}"
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                existing = (
                    db.query(AccountTombstone)
                    .filter(AccountTombstone.user_id == user_id)
                    .first()
                )
                if existing:
                    existing.deletion_id = deletion_id
                    existing.status = "in_progress"
                    existing.started_at = now_iso
                    existing.completed_at = None
                else:
                    db.add(
                        AccountTombstone(
                            user_id=user_id,
                            deletion_id=deletion_id,
                            status="in_progress",
                            started_at=now_iso,
                            completed_at=None,
                        )
                    )
            self._deleted_user_ids.add(user_id)
            return deletion_id

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO account_deletions (deletion_id, user_id, email, phone_number, status, started_at, completed_at)
                VALUES (?, ?, ?, ?, 'in_progress', ?, NULL)
                """,
                (deletion_id, user_id, email, phone_number, now_iso),
            )
            conn.execute("COMMIT")
            self._deleted_user_ids.add(user_id)
            return deletion_id
        finally:
            conn.close()

    def delete_user_registration_data(self, email: Optional[str], phone_number: Optional[str]) -> None:
        """Delete pending registrations, OTP challenges, and rate-limit rows for deleted account."""
        if self._pg_enabled():
            with get_db() as db:
                reg_ids: list[str] = []
                if email:
                    norm_email = email.strip().lower()
                    reg_ids.extend(
                        r[0]
                        for r in db.query(PendingRegistration.registration_id)
                        .filter(PendingRegistration.email == norm_email)
                        .all()
                    )
                    db.query(RateLimitEvent).filter(
                        RateLimitEvent.scope == "otp",
                        RateLimitEvent.scope_key == f"email:{norm_email}",
                    ).delete(synchronize_session=False)
                    db.query(PendingRegistration).filter(
                        PendingRegistration.email == norm_email
                    ).delete(synchronize_session=False)
                if phone_number:
                    reg_ids.extend(
                        r[0]
                        for r in db.query(PendingRegistration.registration_id)
                        .filter(PendingRegistration.normalised_phone_number == phone_number)
                        .all()
                    )
                    db.query(RateLimitEvent).filter(
                        RateLimitEvent.scope == "otp",
                        RateLimitEvent.scope_key == f"phone:{phone_number}",
                    ).delete(synchronize_session=False)
                    db.query(PendingRegistration).filter(
                        PendingRegistration.normalised_phone_number == phone_number
                    ).delete(synchronize_session=False)
                for rid in set(reg_ids):
                    db.query(OtpChallenge).filter(
                        OtpChallenge.registration_id == rid
                    ).delete(synchronize_session=False)
                    db.query(RateLimitEvent).filter(
                        RateLimitEvent.scope == "otp",
                        RateLimitEvent.scope_key.like(f"reg:{rid}:%"),
                    ).delete(synchronize_session=False)
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            reg_ids = []
            if email:
                reg_ids.extend(
                    r[0]
                    for r in conn.execute(
                        "SELECT registration_id FROM pending_registrations WHERE email = ?",
                        (email.strip().lower(),),
                    ).fetchall()
                )
                conn.execute("DELETE FROM otp_rate_limits WHERE scope_key = ?", (f"email:{email.strip().lower()}",))
                conn.execute("DELETE FROM pending_registrations WHERE email = ?", (email.strip().lower(),))
            if phone_number:
                reg_ids.extend(
                    r[0]
                    for r in conn.execute(
                        "SELECT registration_id FROM pending_registrations WHERE normalised_phone_number = ?",
                        (phone_number,),
                    ).fetchall()
                )
                conn.execute("DELETE FROM otp_rate_limits WHERE scope_key = ?", (f"phone:{phone_number}",))
                conn.execute("DELETE FROM pending_registrations WHERE normalised_phone_number = ?", (phone_number,))
            for rid in set(reg_ids):
                conn.execute("DELETE FROM otp_challenges WHERE registration_id = ?", (rid,))
                conn.execute("DELETE FROM otp_rate_limits WHERE scope_key LIKE ?", (f"reg:{rid}:%",))
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def complete_account_deletion(self, deletion_id: str) -> None:
        """Mark deletion completed and anonymise PII in the deletion journal."""
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                db.query(AccountTombstone).filter(
                    AccountTombstone.deletion_id == deletion_id
                ).update(
                    {"status": "completed", "completed_at": now_iso},
                    synchronize_session=False,
                )
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE account_deletions
                SET status = 'completed', email = NULL, phone_number = NULL, completed_at = ?
                WHERE deletion_id = ?
                """,
                (now_iso, deletion_id),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def get_interrupted_deletions(self) -> list[Dict[str, Any]]:
        if self._pg_enabled():
            with get_db() as db:
                rows = (
                    db.query(AccountTombstone)
                    .filter(AccountTombstone.status == "in_progress")
                    .all()
                )
                return [
                    {
                        "deletion_id": r.deletion_id,
                        "user_id": r.user_id,
                        "email": None,
                        "phone_number": None,
                    }
                    for r in rows
                ]

        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT deletion_id, user_id, email, phone_number FROM account_deletions WHERE status = 'in_progress'"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
