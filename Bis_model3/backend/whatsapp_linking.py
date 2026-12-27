"""
ISense BIS Certification Assistance — Secure WhatsApp Account Linking Store

Implements:
- Strict E.164 phone number validation and normalization
- Cryptographically secure 6-digit OTP generation with salted PBKDF2-SHA256 hashing
- Expiry (10 min) and attempt-limit (5 attempts) enforcement
- Dedicated SQLite `whatsapp_links` model with partial UNIQUE constraints:
    1) One active verified phone number -> at most one ISense user
    2) One ISense user -> at most one active verified WhatsApp number
- Atomic `BEGIN IMMEDIATE` transactions for simultaneous linking safety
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
from typing import Any, Callable, Dict, Optional

from sqlalchemy import case
from sqlalchemy.exc import IntegrityError

from db.database import get_database_url, get_db
from db.models import WhatsappLink, WhatsappOtpChallenge

E164_REGEX = re.compile(r"^\+[1-9]\d{6,14}$")
OTP_TTL_SECONDS = 600
OTP_MAX_ATTEMPTS = 5
PBKDF2_ITERATIONS = 100_000


class WhatsAppLinkingError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_e164_phone(raw_phone: str) -> str:
    """Validate and normalize a phone number to strict E.164 format (e.g. +919876543210)."""
    if not raw_phone or not isinstance(raw_phone, str):
        raise WhatsAppLinkingError("Enter a valid WhatsApp number with country code.", 422)

    cleaned = re.sub(r"[\s\-\(\)\.]+", "", raw_phone.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif not cleaned.startswith("+"):
        if cleaned.isdigit():
            cleaned = "+" + cleaned
        else:
            raise WhatsAppLinkingError(
                "Phone number must include country code in E.164 format (e.g. +919876543210).",
                422,
            )

    if not E164_REGEX.match(cleaned):
        raise WhatsAppLinkingError(
            "Invalid phone number. Include country code and 7 to 15 digits (e.g. +919876543210).",
            422,
        )
    return cleaned


def mask_e164_phone(e164_phone: Optional[str]) -> Optional[str]:
    """Mask middle digits of an E.164 number for safe UI/log display."""
    if not e164_phone:
        return None
    if len(e164_phone) <= 6:
        return e164_phone[:2] + "*" * max(0, len(e164_phone) - 2)
    prefix = e164_phone[:3]
    suffix = e164_phone[-4:]
    masked_len = max(2, len(e164_phone) - len(prefix) - len(suffix))
    return f"{prefix} {'*' * masked_len}{suffix}"


def _hash_otp(otp: str, salt_hex: Optional[str] = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", otp.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{salt.hex()}${dk.hex()}"


def _verify_otp_hash(submitted_otp: str, stored_hash: str) -> bool:
    try:
        salt_hex, expected_hex = stored_hash.split("$", 1)
    except ValueError:
        return False
    candidate = _hash_otp(submitted_otp, salt_hex=salt_hex)
    return hmac.compare_digest(candidate, stored_hash)


class WhatsAppLinkStore:
    """SQLite-backed store enforcing 1:1 WhatsApp <-> ISense user account linking."""

    def __init__(self, db_path: Optional[str] = None):
        self._explicit_db_path = db_path
        if self._pg_enabled():
            self.db_path = ""
            return

        if db_path is None:
            env_path = os.getenv("ISENSE_WHATSAPP_LINKS_DB")
            if env_path:
                db_path = os.path.abspath(env_path)
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))
                storage_dir = os.path.join(base_dir, "storage")
                os.makedirs(storage_dir, exist_ok=True)
                db_path = os.path.join(storage_dir, "whatsapp_links.sqlite3")
        else:
            db_path = os.path.abspath(db_path)

        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self._init_schema()

    def _pg_enabled(self) -> bool:
        return bool(get_database_url()) and self._explicit_db_path is None

    @staticmethod
    def _format_pg_status(row: Optional[WhatsappLink]) -> Dict[str, Any]:
        if not row or row.status == "disconnected":
            return {
                "status": "not_connected",
                "maskedPhone": None,
                "verified": False,
                "linkedAt": None,
                "lastMessageAt": None,
            }
        return {
            "id": row.id,
            "status": row.status,
            "maskedPhone": mask_e164_phone(row.phone_number),
            "verified": bool(row.verified),
            "linkedAt": row.linked_at,
            "lastMessageAt": row.last_message_at,
        }

    @staticmethod
    def _pg_row_to_dict(row: WhatsappLink) -> Dict[str, Any]:
        return {
            "id": row.id,
            "user_id": row.user_id,
            "phone_number": row.phone_number,
            "verified": int(bool(row.verified)),
            "status": row.status,
            "linked_at": row.linked_at,
            "last_message_at": row.last_message_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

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
                CREATE TABLE IF NOT EXISTS whatsapp_links (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    linked_at TEXT,
                    last_message_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_whatsapp_active_phone
                ON whatsapp_links(phone_number)
                WHERE status = 'connected' AND verified = 1
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_whatsapp_active_user
                ON whatsapp_links(user_id)
                WHERE status = 'connected' AND verified = 1
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS whatsapp_otp_challenges (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    otp_hash TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    consumed INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
        finally:
            conn.close()

    @staticmethod
    def _format_status(row: Optional[sqlite3.Row]) -> Dict[str, Any]:
        if not row or row["status"] == "disconnected":
            return {
                "status": "not_connected",
                "maskedPhone": None,
                "verified": False,
                "linkedAt": None,
                "lastMessageAt": None,
            }
        return {
            "id": row["id"],
            "status": row["status"],
            "maskedPhone": mask_e164_phone(row["phone_number"]),
            "verified": bool(row["verified"]),
            "linkedAt": row["linked_at"],
            "lastMessageAt": row["last_message_at"],
        }

    def get_user_status(self, user_id: str) -> Dict[str, Any]:
        if self._pg_enabled():
            with get_db() as db:
                row = (
                    db.query(WhatsappLink)
                    .filter(
                        WhatsappLink.user_id == user_id,
                        WhatsappLink.status.in_(["connected", "pending_verification"]),
                    )
                    .order_by(
                        case((WhatsappLink.status == "connected", 0), else_=1),
                        WhatsappLink.updated_at.desc(),
                    )
                    .first()
                )
                return self._format_pg_status(row)

        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM whatsapp_links
                WHERE user_id = ? AND status IN ('connected', 'pending_verification')
                ORDER BY CASE WHEN status = 'connected' THEN 0 ELSE 1 END, updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            return self._format_status(row)
        finally:
            conn.close()

    def create_otp_challenge(self, user_id: str, raw_phone: str) -> Dict[str, Any]:
        """Validate E.164 phone, enforce uniqueness, and create a salted-hashed OTP challenge."""
        e164 = normalize_e164_phone(raw_phone)
        otp = f"{secrets.randbelow(900000) + 100000}"
        otp_hash = _hash_otp(otp)
        now = time.time()
        now_dt = datetime.now(timezone.utc)
        now_iso = _utc_now_iso()

        if self._pg_enabled():
            with get_db() as db:
                existing_phone = (
                    db.query(WhatsappLink)
                    .filter(
                        WhatsappLink.phone_number == e164,
                        WhatsappLink.status == "connected",
                        WhatsappLink.verified.is_(True),
                    )
                    .first()
                )
                if existing_phone and existing_phone.user_id != user_id:
                    raise WhatsAppLinkingError(
                        "This WhatsApp number is already linked to another ISense account.",
                        409,
                    )

                existing_user = (
                    db.query(WhatsappLink)
                    .filter(
                        WhatsappLink.user_id == user_id,
                        WhatsappLink.status == "connected",
                        WhatsappLink.verified.is_(True),
                    )
                    .first()
                )
                if existing_user and existing_user.phone_number != e164:
                    raise WhatsAppLinkingError(
                        "Your account already has an active WhatsApp number. Disconnect it before linking a new number.",
                        409,
                    )
                if existing_user and existing_user.phone_number == e164:
                    raise WhatsAppLinkingError(
                        "This WhatsApp number is already verified and linked to your account.",
                        409,
                    )

                db.query(WhatsappOtpChallenge).filter(
                    WhatsappOtpChallenge.user_id == user_id,
                    WhatsappOtpChallenge.consumed.is_(False),
                ).update({"consumed": True}, synchronize_session=False)

                db.query(WhatsappLink).filter(
                    WhatsappLink.user_id == user_id,
                    WhatsappLink.status == "pending_verification",
                ).delete(synchronize_session=False)

                # uq_wa_link_phone is a table-wide unique constraint on phone_number
                db.query(WhatsappLink).filter(
                    WhatsappLink.phone_number == e164,
                    WhatsappLink.status != "connected",
                ).delete(synchronize_session=False)

                link_id = f"wal-{uuid.uuid4().hex[:12]}"
                challenge_id = f"otp-{uuid.uuid4().hex[:12]}"
                try:
                    db.add(
                        WhatsappLink(
                            id=link_id,
                            user_id=user_id,
                            phone_number=e164,
                            verified=False,
                            status="pending_verification",
                            linked_at=None,
                            last_message_at=None,
                            created_at=now_iso,
                            updated_at=now_iso,
                        )
                    )
                    db.add(
                        WhatsappOtpChallenge(
                            id=challenge_id,
                            user_id=user_id,
                            phone_number=e164,
                            otp_hash=otp_hash,
                            expires_at=now_dt + timedelta(seconds=OTP_TTL_SECONDS),
                            attempts=0,
                            max_attempts=OTP_MAX_ATTEMPTS,
                            consumed=False,
                            created_at=now_dt,
                        )
                    )
                    db.flush()
                except IntegrityError:
                    raise WhatsAppLinkingError(
                        "This WhatsApp number or account is already actively linked.",
                        409,
                    )

            return {
                "challengeId": challenge_id,
                "linkId": link_id,
                "e164Phone": e164,
                "maskedPhone": mask_e164_phone(e164),
                "otp": otp,
                "expiresInSeconds": OTP_TTL_SECONDS,
            }

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")

            existing_phone = conn.execute(
                """
                SELECT user_id FROM whatsapp_links
                WHERE phone_number = ? AND status = 'connected' AND verified = 1
                LIMIT 1
                """,
                (e164,),
            ).fetchone()
            if existing_phone and existing_phone["user_id"] != user_id:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "This WhatsApp number is already linked to another ISense account.",
                    409,
                )

            existing_user = conn.execute(
                """
                SELECT phone_number FROM whatsapp_links
                WHERE user_id = ? AND status = 'connected' AND verified = 1
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            if existing_user and existing_user["phone_number"] != e164:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "Your account already has an active WhatsApp number. Disconnect it before linking a new number.",
                    409,
                )
            if existing_user and existing_user["phone_number"] == e164:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "This WhatsApp number is already verified and linked to your account.",
                    409,
                )

            # Invalidate prior pending challenges for this user
            conn.execute(
                """
                UPDATE whatsapp_otp_challenges
                SET consumed = 1
                WHERE user_id = ? AND consumed = 0
                """,
                (user_id,),
            )

            # Replace any prior pending link row for this user
            conn.execute(
                """
                DELETE FROM whatsapp_links
                WHERE user_id = ? AND status = 'pending_verification'
                """,
                (user_id,),
            )

            link_id = f"wal-{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO whatsapp_links
                (id, user_id, phone_number, verified, status, linked_at, last_message_at, created_at, updated_at)
                VALUES (?, ?, ?, 0, 'pending_verification', NULL, NULL, ?, ?)
                """,
                (link_id, user_id, e164, now_iso, now_iso),
            )

            challenge_id = f"otp-{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO whatsapp_otp_challenges
                (id, user_id, phone_number, otp_hash, expires_at, attempts, max_attempts, consumed, created_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, 0, ?)
                """,
                (challenge_id, user_id, e164, otp_hash, now + OTP_TTL_SECONDS, OTP_MAX_ATTEMPTS, now),
            )
            conn.execute("COMMIT")

            return {
                "challengeId": challenge_id,
                "linkId": link_id,
                "e164Phone": e164,
                "maskedPhone": mask_e164_phone(e164),
                "otp": otp,
                "expiresInSeconds": OTP_TTL_SECONDS,
            }
        except WhatsAppLinkingError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def rollback_pending_challenge(self, user_id: str, challenge_id: str) -> None:
        """Clean up a pending challenge if outbound WhatsApp delivery failed."""
        if self._pg_enabled():
            with get_db() as db:
                db.query(WhatsappOtpChallenge).filter(
                    WhatsappOtpChallenge.id == challenge_id,
                    WhatsappOtpChallenge.user_id == user_id,
                ).update({"consumed": True}, synchronize_session=False)
                db.query(WhatsappLink).filter(
                    WhatsappLink.user_id == user_id,
                    WhatsappLink.status == "pending_verification",
                ).delete(synchronize_session=False)
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE id = ? AND user_id = ?",
                (challenge_id, user_id),
            )
            conn.execute(
                "DELETE FROM whatsapp_links WHERE user_id = ? AND status = 'pending_verification'",
                (user_id,),
            )
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        finally:
            conn.close()

    def verify_otp(self, user_id: str, raw_phone: str, submitted_otp: str) -> Dict[str, Any]:
        """Verify OTP atomically and activate the 1:1 WhatsApp account link."""
        e164 = normalize_e164_phone(raw_phone)
        clean_otp = re.sub(r"\s+", "", (submitted_otp or "").strip())
        if not re.match(r"^\d{6}$", clean_otp):
            raise WhatsAppLinkingError("Enter the 6-digit verification code.", 422)

        now = time.time()
        now_dt = datetime.now(timezone.utc)
        now_iso = _utc_now_iso()

        if self._pg_enabled():
            error_to_raise: Optional[WhatsAppLinkingError] = None
            result: Optional[Dict[str, Any]] = None
            with get_db() as db:
                challenge = (
                    db.query(WhatsappOtpChallenge)
                    .filter(
                        WhatsappOtpChallenge.user_id == user_id,
                        WhatsappOtpChallenge.phone_number == e164,
                        WhatsappOtpChallenge.consumed.is_(False),
                    )
                    .order_by(WhatsappOtpChallenge.created_at.desc())
                    .with_for_update()
                    .first()
                )
                if not challenge:
                    raise WhatsAppLinkingError(
                        "No active verification request found for this number. Request a new code.",
                        400,
                    )

                exp = challenge.expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if now_dt > exp:
                    challenge.consumed = True
                    error_to_raise = WhatsAppLinkingError(
                        "Verification code has expired. Please request a new code.",
                        400,
                    )
                elif int(challenge.attempts) >= int(challenge.max_attempts):
                    challenge.consumed = True
                    error_to_raise = WhatsAppLinkingError(
                        "Maximum verification attempts exceeded. Please request a new code.",
                        429,
                    )
                elif not _verify_otp_hash(clean_otp, challenge.otp_hash):
                    new_attempts = int(challenge.attempts) + 1
                    consumed = new_attempts >= int(challenge.max_attempts)
                    challenge.attempts = new_attempts
                    challenge.consumed = consumed
                    if consumed:
                        error_to_raise = WhatsAppLinkingError(
                            "Invalid verification code. Maximum attempts exceeded; request a new code.",
                            429,
                        )
                    else:
                        remaining = int(challenge.max_attempts) - new_attempts
                        error_to_raise = WhatsAppLinkingError(
                            f"Invalid verification code. {remaining} attempt(s) remaining.",
                            400,
                        )
                else:
                    other_active = (
                        db.query(WhatsappLink)
                        .filter(
                            WhatsappLink.phone_number == e164,
                            WhatsappLink.status == "connected",
                            WhatsappLink.verified.is_(True),
                            WhatsappLink.user_id != user_id,
                        )
                        .first()
                    )
                    if other_active:
                        challenge.consumed = True
                        error_to_raise = WhatsAppLinkingError(
                            "This WhatsApp number was just linked to another ISense account.",
                            409,
                        )
                    else:
                        user_active = (
                            db.query(WhatsappLink)
                            .filter(
                                WhatsappLink.user_id == user_id,
                                WhatsappLink.status == "connected",
                                WhatsappLink.verified.is_(True),
                            )
                            .first()
                        )
                        if user_active:
                            challenge.consumed = True
                            error_to_raise = WhatsAppLinkingError(
                                "Your account already has an active WhatsApp number.",
                                409,
                            )
                        else:
                            challenge.consumed = True
                            pending_row = (
                                db.query(WhatsappLink)
                                .filter(
                                    WhatsappLink.user_id == user_id,
                                    WhatsappLink.phone_number == e164,
                                    WhatsappLink.status == "pending_verification",
                                )
                                .order_by(WhatsappLink.created_at.desc())
                                .first()
                            )
                            try:
                                if pending_row:
                                    pending_row.verified = True
                                    pending_row.status = "connected"
                                    pending_row.linked_at = now_iso
                                    pending_row.updated_at = now_iso
                                    db.flush()
                                    result = self._format_pg_status(pending_row)
                                else:
                                    db.query(WhatsappLink).filter(
                                        WhatsappLink.phone_number == e164,
                                        WhatsappLink.status != "connected",
                                    ).delete(synchronize_session=False)
                                    link = WhatsappLink(
                                        id=f"wal-{uuid.uuid4().hex[:12]}",
                                        user_id=user_id,
                                        phone_number=e164,
                                        verified=True,
                                        status="connected",
                                        linked_at=now_iso,
                                        last_message_at=None,
                                        created_at=now_iso,
                                        updated_at=now_iso,
                                    )
                                    db.add(link)
                                    db.flush()
                                    result = self._format_pg_status(link)
                            except IntegrityError:
                                raise WhatsAppLinkingError(
                                    "This WhatsApp number or account is already actively linked.",
                                    409,
                                )
            if error_to_raise is not None:
                raise error_to_raise
            return result  # type: ignore[return-value]
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")

            challenge = conn.execute(
                """
                SELECT * FROM whatsapp_otp_challenges
                WHERE user_id = ? AND phone_number = ? AND consumed = 0
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id, e164),
            ).fetchone()

            if not challenge:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "No active verification request found for this number. Request a new code.",
                    400,
                )

            if now > float(challenge["expires_at"]):
                conn.execute(
                    "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE id = ?",
                    (challenge["id"],),
                )
                conn.execute("COMMIT")
                raise WhatsAppLinkingError(
                    "Verification code has expired. Please request a new code.",
                    400,
                )

            attempts = int(challenge["attempts"])
            max_attempts = int(challenge["max_attempts"])
            if attempts >= max_attempts:
                conn.execute(
                    "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE id = ?",
                    (challenge["id"],),
                )
                conn.execute("COMMIT")
                raise WhatsAppLinkingError(
                    "Maximum verification attempts exceeded. Please request a new code.",
                    429,
                )

            if not _verify_otp_hash(clean_otp, challenge["otp_hash"]):
                new_attempts = attempts + 1
                consumed = 1 if new_attempts >= max_attempts else 0
                conn.execute(
                    "UPDATE whatsapp_otp_challenges SET attempts = ?, consumed = ? WHERE id = ?",
                    (new_attempts, consumed, challenge["id"]),
                )
                conn.execute("COMMIT")
                if consumed:
                    raise WhatsAppLinkingError(
                        "Invalid verification code. Maximum attempts exceeded; request a new code.",
                        429,
                    )
                remaining = max_attempts - new_attempts
                raise WhatsAppLinkingError(
                    f"Invalid verification code. {remaining} attempt(s) remaining.",
                    400,
                )

            # OTP matched — enforce atomic 1:1 uniqueness before activating
            other_active = conn.execute(
                """
                SELECT user_id FROM whatsapp_links
                WHERE phone_number = ? AND status = 'connected' AND verified = 1 AND user_id != ?
                LIMIT 1
                """,
                (e164, user_id),
            ).fetchone()
            if other_active:
                conn.execute(
                    "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE id = ?",
                    (challenge["id"],),
                )
                conn.execute("COMMIT")
                raise WhatsAppLinkingError(
                    "This WhatsApp number was just linked to another ISense account.",
                    409,
                )

            user_active = conn.execute(
                """
                SELECT phone_number FROM whatsapp_links
                WHERE user_id = ? AND status = 'connected' AND verified = 1
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            if user_active:
                conn.execute(
                    "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE id = ?",
                    (challenge["id"],),
                )
                conn.execute("COMMIT")
                raise WhatsAppLinkingError(
                    "Your account already has an active WhatsApp number.",
                    409,
                )

            conn.execute(
                "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE id = ?",
                (challenge["id"],),
            )

            pending_row = conn.execute(
                """
                SELECT id FROM whatsapp_links
                WHERE user_id = ? AND phone_number = ? AND status = 'pending_verification'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id, e164),
            ).fetchone()

            try:
                if pending_row:
                    link_id = pending_row["id"]
                    conn.execute(
                        """
                        UPDATE whatsapp_links
                        SET verified = 1, status = 'connected', linked_at = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (now_iso, now_iso, link_id),
                    )
                else:
                    conn.execute(
                        "DELETE FROM whatsapp_links WHERE phone_number = ? AND status != 'connected'",
                        (e164,),
                    )
                    link_id = f"wal-{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        """
                        INSERT INTO whatsapp_links
                        (id, user_id, phone_number, verified, status, linked_at, last_message_at, created_at, updated_at)
                        VALUES (?, ?, ?, 1, 'connected', ?, NULL, ?, ?)
                        """,
                        (link_id, user_id, e164, now_iso, now_iso, now_iso),
                    )
                conn.execute("COMMIT")
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "This WhatsApp number or account is already actively linked.",
                    409,
                )

            row = conn.execute("SELECT * FROM whatsapp_links WHERE id = ?", (link_id,)).fetchone()
            return self._format_status(row)
        except WhatsAppLinkingError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def unlink_user(self, user_id: str) -> Dict[str, Any]:
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                db.query(WhatsappLink).filter(
                    WhatsappLink.user_id == user_id,
                    WhatsappLink.status.in_(["connected", "pending_verification"]),
                ).update(
                    {"status": "disconnected", "verified": False, "updated_at": now_iso},
                    synchronize_session=False,
                )
                db.query(WhatsappOtpChallenge).filter(
                    WhatsappOtpChallenge.user_id == user_id,
                    WhatsappOtpChallenge.consumed.is_(False),
                ).update({"consumed": True}, synchronize_session=False)
            return self._format_pg_status(None)

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE whatsapp_links
                SET status = 'disconnected', verified = 0, updated_at = ?
                WHERE user_id = ? AND status IN ('connected', 'pending_verification')
                """,
                (now_iso, user_id),
            )
            conn.execute(
                "UPDATE whatsapp_otp_challenges SET consumed = 1 WHERE user_id = ? AND consumed = 0",
                (user_id,),
            )
            conn.execute("COMMIT")
            return self._format_status(None)
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def get_active_link_by_phone(self, raw_phone: str) -> Optional[Dict[str, Any]]:
        try:
            e164 = normalize_e164_phone(raw_phone)
        except WhatsAppLinkingError:
            return None

        if self._pg_enabled():
            with get_db() as db:
                row = (
                    db.query(WhatsappLink)
                    .filter(
                        WhatsappLink.phone_number == e164,
                        WhatsappLink.status == "connected",
                        WhatsappLink.verified.is_(True),
                    )
                    .first()
                )
                if not row:
                    return None
                return self._pg_row_to_dict(row)

        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM whatsapp_links
                WHERE phone_number = ? AND status = 'connected' AND verified = 1
                LIMIT 1
                """,
                (e164,),
            ).fetchone()
            if not row:
                return None
            return dict(row)
        finally:
            conn.close()

    def touch_last_message(self, link_id: str) -> None:
        now_iso = _utc_now_iso()
        if self._pg_enabled():
            with get_db() as db:
                db.query(WhatsappLink).filter(WhatsappLink.id == link_id).update(
                    {"last_message_at": now_iso, "updated_at": now_iso},
                    synchronize_session=False,
                )
            return

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE whatsapp_links SET last_message_at = ?, updated_at = ? WHERE id = ?",
                (now_iso, now_iso, link_id),
            )
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        finally:
            conn.close()

    def link_verified_user_atomic(self, user_id: str, raw_phone: str) -> Dict[str, Any]:
        """Atomically create an active verified WhatsApp link for a newly activated user."""
        e164 = normalize_e164_phone(raw_phone)
        now_iso = _utc_now_iso()
        link_id = f"wal-{uuid.uuid4().hex[:12]}"

        if self._pg_enabled():
            with get_db() as db:
                existing_phone = (
                    db.query(WhatsappLink)
                    .filter(
                        WhatsappLink.phone_number == e164,
                        WhatsappLink.status == "connected",
                        WhatsappLink.verified.is_(True),
                    )
                    .first()
                )
                if existing_phone and existing_phone.user_id != user_id:
                    raise WhatsAppLinkingError(
                        "This WhatsApp number is already linked to another ISense account.",
                        409,
                    )

                existing_user = (
                    db.query(WhatsappLink)
                    .filter(
                        WhatsappLink.user_id == user_id,
                        WhatsappLink.status == "connected",
                        WhatsappLink.verified.is_(True),
                    )
                    .first()
                )
                if existing_user:
                    raise WhatsAppLinkingError(
                        "This ISense account already has an active WhatsApp number.",
                        409,
                    )

                db.query(WhatsappLink).filter(
                    WhatsappLink.phone_number == e164,
                    WhatsappLink.status != "connected",
                ).delete(synchronize_session=False)

                try:
                    link = WhatsappLink(
                        id=link_id,
                        user_id=user_id,
                        phone_number=e164,
                        verified=True,
                        status="connected",
                        linked_at=now_iso,
                        last_message_at=None,
                        created_at=now_iso,
                        updated_at=now_iso,
                    )
                    db.add(link)
                    db.flush()
                    return self._format_pg_status(link)
                except IntegrityError:
                    raise WhatsAppLinkingError(
                        "This WhatsApp number or account is already actively linked.",
                        409,
                    )

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing_phone = conn.execute(
                """
                SELECT user_id FROM whatsapp_links
                WHERE phone_number = ? AND status = 'connected' AND verified = 1
                LIMIT 1
                """,
                (e164,),
            ).fetchone()
            if existing_phone and existing_phone["user_id"] != user_id:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "This WhatsApp number is already linked to another ISense account.",
                    409,
                )

            existing_user = conn.execute(
                """
                SELECT phone_number FROM whatsapp_links
                WHERE user_id = ? AND status = 'connected' AND verified = 1
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            if existing_user:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "This ISense account already has an active WhatsApp number.",
                    409,
                )

            try:
                conn.execute(
                    "DELETE FROM whatsapp_links WHERE phone_number = ? AND status != 'connected'",
                    (e164,),
                )
                conn.execute(
                    """
                    INSERT INTO whatsapp_links
                    (id, user_id, phone_number, verified, status, linked_at, last_message_at, created_at, updated_at)
                    VALUES (?, ?, ?, 1, 'connected', ?, NULL, ?, ?)
                    """,
                    (link_id, user_id, e164, now_iso, now_iso, now_iso),
                )
                conn.execute("COMMIT")
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK")
                raise WhatsAppLinkingError(
                    "This WhatsApp number or account is already actively linked.",
                    409,
                )

            row = conn.execute("SELECT * FROM whatsapp_links WHERE id = ?", (link_id,)).fetchone()
            return self._format_status(row)
        except WhatsAppLinkingError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def release_if_owner_inactive(
        self,
        raw_phone: str,
        is_owner_active: Callable[[str], bool],
    ) -> bool:
        """
        Safely release a WhatsApp mapping only when its owning user_id is deleted,
        tombstoned, or no longer exists. Never touches an active user's mapping.
        """
        try:
            e164 = normalize_e164_phone(raw_phone)
        except WhatsAppLinkingError:
            return False

        if self._pg_enabled():
            with get_db() as db:
                row = (
                    db.query(WhatsappLink)
                    .filter(WhatsappLink.phone_number == e164)
                    .first()
                )
                if not row or is_owner_active(row.user_id):
                    return False
                stale_uid = row.user_id
                db.query(WhatsappOtpChallenge).filter(
                    WhatsappOtpChallenge.user_id == stale_uid
                ).delete(synchronize_session=False)
                db.query(WhatsappLink).filter(
                    WhatsappLink.user_id == stale_uid,
                    WhatsappLink.phone_number == e164,
                ).delete(synchronize_session=False)
                return True

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT user_id FROM whatsapp_links WHERE phone_number = ? LIMIT 1",
                (e164,),
            ).fetchone()
            if not row or is_owner_active(row["user_id"]):
                conn.execute("ROLLBACK")
                return False
            stale_uid = row["user_id"]
            conn.execute("DELETE FROM whatsapp_otp_challenges WHERE user_id = ?", (stale_uid,))
            conn.execute("DELETE FROM whatsapp_links WHERE user_id = ? AND phone_number = ?", (stale_uid, e164))
            conn.execute("COMMIT")
            return True
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def delete_user_data(self, user_id: str) -> Optional[str]:
        """Permanently delete all WhatsApp links and OTP challenges for a deleted user. Returns last phone if any."""
        if self._pg_enabled():
            with get_db() as db:
                row = (
                    db.query(WhatsappLink)
                    .filter(WhatsappLink.user_id == user_id)
                    .order_by(WhatsappLink.updated_at.desc())
                    .first()
                )
                phone = row.phone_number if row else None
                db.query(WhatsappOtpChallenge).filter(
                    WhatsappOtpChallenge.user_id == user_id
                ).delete(synchronize_session=False)
                db.query(WhatsappLink).filter(
                    WhatsappLink.user_id == user_id
                ).delete(synchronize_session=False)
                return phone

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT phone_number FROM whatsapp_links WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            phone = row["phone_number"] if row else None
            conn.execute("DELETE FROM whatsapp_otp_challenges WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM whatsapp_links WHERE user_id = ?", (user_id,))
            conn.execute("COMMIT")
            return phone
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()


WhatsAppLinkingStore = WhatsAppLinkStore
