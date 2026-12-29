"""
ISense Stage 2.13: Complete 47-Table Normalised PostgreSQL Relational Schema (SQLAlchemy 2.x).
Architecture: Option C — Local PostgreSQL 16 + Future Managed PostgreSQL (Supabase).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.database import Base

JSONType = JSON().with_variant(JSONB, "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# 1. Tenancy & Identity (Tables 1-16)
# =============================================================================


class Organisation(Base):
    __tablename__ = "organisations"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended', 'archived')", name="ck_organisations_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    country: Mapped[str] = mapped_column(String(100), nullable=False, default="India", index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    extra_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('manufacturer', 'reviewer', 'admin', 'security_admin', 'super_admin')",
            name="ck_users_role",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    user_type: Mapped[str] = mapped_column(String(64), nullable=False, default="Manufacturer")
    role: Mapped[str] = mapped_column(String(64), nullable=False, default="manufacturer", index=True)
    organisation: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    whatsapp_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    account_status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    suspended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    suspended_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    suspension_reason: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    role_changed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    role_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    preferences_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    extra_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class OrganisationMembership(Base):
    __tablename__ = "organisation_memberships"
    __table_args__ = (
        UniqueConstraint("organisation_id", "user_id", name="uq_org_membership_org_user"),
        CheckConstraint(
            "member_role IN ('OWNER', 'ADMIN', 'MEMBER', 'AIR_REPRESENTATIVE')",
            name="ck_org_membership_role",
        ),
        CheckConstraint(
            "status IN ('active', 'invited', 'revoked', 'archived')",
            name="ck_org_membership_status",
        ),
        Index("idx_org_memberships_user_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    member_role: Mapped[str] = mapped_column(String(32), nullable=False, default="OWNER")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    invited_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class ManufacturerProfile(Base):
    __tablename__ = "manufacturer_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    legal_entity: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    applicant_country: Mapped[str] = mapped_column(String(100), nullable=False, default="India")
    country_of_manufacture: Mapped[str] = mapped_column(String(100), nullable=False, default="India", index=True)
    is_foreign_manufacturer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    factory_location: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    company_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class ManufacturerFactory(Base):
    __tablename__ = "manufacturer_factories"
    __table_args__ = (
        UniqueConstraint("organisation_id", "id", name="uq_mfg_factories_org_id"),
        CheckConstraint("status IN ('active', 'archived')", name="ck_mfg_factories_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    factory_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    country: Mapped[str] = mapped_column(String(100), nullable=False, default="India")
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_foreign: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class AuthorisedRepresentative(Base):
    __tablename__ = "authorised_representatives"
    __table_args__ = (
        CheckConstraint("scope_type IN ('organisation', 'application')", name="ck_air_scope_type"),
        CheckConstraint("status IN ('active', 'expired', 'revoked')", name="ck_air_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    representative_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    representative_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    scope_type: Mapped[str] = mapped_column(String(32), nullable=False, default="organisation")
    application_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    indian_resident_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class UserSession(Base):
    __tablename__ = "user_sessions"

    jti: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    device_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("trusted_devices.id", ondelete="SET NULL"), nullable=True, index=True)


class TrustedDevice(Base):
    """A browser installation registered after successful account authentication."""
    __tablename__ = "trusted_devices"
    __table_args__ = (
        UniqueConstraint("device_token_hash", name="uq_trusted_devices_token_hash"),
        Index("idx_trusted_devices_user_active", "user_id", "revoked_at", "last_seen_at"),
        CheckConstraint("length(device_token_hash) = 64", name="ck_trusted_devices_token_hash_sha256"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    device_name: Mapped[str] = mapped_column(String(160), nullable=False, default="Unknown browser")
    user_agent: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    last_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    last_login_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AccountSecurity(Base):
    __tablename__ = "account_security"

    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    totp_secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pending_totp_secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pending_totp_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    recovery_codes_json: Mapped[List[str]] = mapped_column(JSONType, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class LoginChallenge(Base):
    __tablename__ = "login_challenges"
    __table_args__ = (
        CheckConstraint("challenge_type IN ('totp', 'email')", name="ck_login_challenge_type"),
        CheckConstraint("attempts <= max_attempts", name="ck_login_challenge_attempts"),
        Index("idx_login_challenge_user_expiry", "user_id", "expires_at"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    challenge_type: Mapped[str] = mapped_column(String(16), nullable=False)
    otp_hash: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    otp_salt: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    browser_binding_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class PasskeyCredential(Base):
    __tablename__ = "passkey_credentials"
    __table_args__ = (
        UniqueConstraint("credential_id", name="uq_passkey_credential_id"),
        Index("idx_passkey_user_active", "user_id", "revoked_at", "last_used_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    credential_id: Mapped[str] = mapped_column(Text, nullable=False)
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    sign_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    transports_json: Mapped[List[str]] = mapped_column(JSONType, nullable=False, default=list)
    device_name: Mapped[str] = mapped_column(String(160), nullable=False, default="Passkey")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WebAuthnChallenge(Base):
    __tablename__ = "webauthn_challenges"
    __table_args__ = (
        CheckConstraint("purpose IN ('registration', 'authentication')", name="ck_webauthn_challenge_purpose"),
        Index("idx_webauthn_challenge_user_expiry", "user_id", "expires_at"),
    )

    challenge_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    challenge: Mapped[str] = mapped_column(Text, nullable=False)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    token_hash: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class RateLimitEvent(Base):
    __tablename__ = "rate_limit_events"
    __table_args__ = (
        CheckConstraint("scope IN ('otp', 'password_reset', 'login')", name="ck_rate_limit_scope"),
        Index("idx_rate_limit_scope_key_ts", "scope_key", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class PendingRegistration(Base):
    __tablename__ = "pending_registrations"

    registration_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    normalised_phone_number: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    whatsapp_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    registration_status: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)


class OtpChallenge(Base):
    __tablename__ = "otp_challenges"
    __table_args__ = (
        CheckConstraint("attempts <= max_attempts", name="ck_otp_attempts_lte_max"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    registration_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[str] = mapped_column(String(255), nullable=False)
    otp_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class AccountTombstone(Base):
    __tablename__ = "account_tombstones"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    deletion_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    started_at: Mapped[str] = mapped_column(String(64), nullable=False)
    completed_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class WhatsappLink(Base):
    __tablename__ = "whatsapp_links"
    __table_args__ = (
        UniqueConstraint("phone_number", name="uq_wa_link_phone"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    phone_number: Mapped[str] = mapped_column(String(40), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    linked_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_message_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)


class WhatsappOtpChallenge(Base):
    __tablename__ = "whatsapp_otp_challenges"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    phone_number: Mapped[str] = mapped_column(String(40), nullable=False)
    otp_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class WhatsappQuestionnaireSession(Base):
    __tablename__ = "whatsapp_questionnaire_sessions"

    sender_phone: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    current_step: Mapped[str] = mapped_column(String(64), nullable=False, default="start")
    state_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class SupportTicket(Base):
    __tablename__ = "support_tickets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    organisation_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="general")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


# =============================================================================
# 2. Consent & Legal Holds (Tables 17-20)
# =============================================================================


class ConsentPolicy(Base):
    __tablename__ = "consent_policies"

    policy_version: Mapped[str] = mapped_column(String(32), primary_key=True)
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ConsentEvent(Base):
    """Append-only immutable consent history."""
    __tablename__ = "consent_events"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('accepted_all', 'rejected_optional', 'customised', 'withdrawn')",
            name="ck_consent_events_decision",
        ),
        CheckConstraint("strictly_necessary = true", name="ck_consent_events_strictly_necessary"),
        CheckConstraint("source IN ('banner', 'settings', 'api')", name="ck_consent_events_source"),
        Index("idx_consent_events_user_ts", "user_id", "recorded_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    organisation_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    policy_version: Mapped[str] = mapped_column(
        String(32), ForeignKey("consent_policies.policy_version", ondelete="RESTRICT"), nullable=False
    )
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    strictly_necessary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    analytics: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    functional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    marketing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="banner")
    preference_snapshot: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class LegalHold(Base):
    __tablename__ = "legal_holds"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('organisation', 'user', 'application', 'document', 'audit_event', 'business_audit_event', 'security_event')",
            name="ck_legal_holds_target_type",
        ),
        CheckConstraint(
            "num_nonnulls(organisation_id, user_id, application_id, document_id, audit_event_seq, business_audit_event_id, security_event_id) = 1",
            name="ck_legal_holds_single_target",
        ),
        CheckConstraint(
            "(target_type = 'organisation' AND organisation_id IS NOT NULL) OR "
            "(target_type = 'user' AND user_id IS NOT NULL) OR "
            "(target_type = 'application' AND application_id IS NOT NULL) OR "
            "(target_type = 'document' AND document_id IS NOT NULL) OR "
            "(target_type = 'audit_event' AND audit_event_seq IS NOT NULL) OR "
            "(target_type = 'business_audit_event' AND business_audit_event_id IS NOT NULL) OR "
            "(target_type = 'security_event' AND security_event_id IS NOT NULL)",
            name="ck_legal_holds_target_match",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    organisation_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    application_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("applications.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    document_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("application_documents.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    audit_event_seq: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("audit_events.seq", ondelete="RESTRICT"), nullable=True, index=True
    )
    business_audit_event_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("business_audit_events.event_id", ondelete="RESTRICT"), nullable=True, index=True
    )
    security_event_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("security_events.event_id", ondelete="RESTRICT"), nullable=True, index=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    placed_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    release_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class LegalHoldHistory(Base):
    """Append-only immutable legal-hold lifecycle log."""
    __tablename__ = "legal_hold_history"
    __table_args__ = (
        CheckConstraint("action IN ('PLACED', 'RELEASED')", name="ck_legal_hold_history_action"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    hold_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("legal_holds.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


# =============================================================================
# 3. Applications, Documents & Regulatory (Tables 21-37)
# =============================================================================


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("organisation_id", "id", name="uq_apps_org_id"),
        ForeignKeyConstraint(
            ["organisation_id", "factory_id"],
            ["manufacturer_factories.organisation_id", "manufacturer_factories.id"],
            ondelete="RESTRICT",
            name="fk_apps_org_factory",
        ),
        Index("idx_apps_org_status", "organisation_id", "status"),
        Index("idx_apps_user_status", "created_by_user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    created_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    factory_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    product_name: Mapped[str] = mapped_column(String(255), nullable=False)
    product_category: Mapped[str] = mapped_column(String(150), nullable=False, default="")
    manufacturer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    model_number: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    country_of_origin: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    country_of_manufacture: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    certification_scheme: Mapped[str] = mapped_column(String(150), nullable=False, default="Under Determination")
    standard_code: Mapped[str] = mapped_column(String(150), nullable=False, default="Under Determination")
    standard_title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="Documents Pending", index=True)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_stage: Mapped[str] = mapped_column(String(150), nullable=False, default="Requirement Checklist & Documentation")
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    regulatory_profile_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    extra_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class ApplicationRequirement(Base):
    __tablename__ = "application_requirements"
    __table_args__ = (
        UniqueConstraint("application_id", "id", name="uq_reqs_app_id"),
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_reqs_org_app",
        ),
        Index("idx_reqs_app_status", "application_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="pending")
    document_status: Mapped[str] = mapped_column(String(64), nullable=False, default="NOT UPLOADED")
    verification_status: Mapped[str] = mapped_column(String(64), nullable=False, default="NOT UPLOADED")
    source: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    section_ref: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    extra_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)


class ApplicationDocument(Base):
    __tablename__ = "application_documents"
    __table_args__ = (
        UniqueConstraint("organisation_id", "id", name="uq_docs_org_id"),
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_docs_org_app",
        ),
        ForeignKeyConstraint(
            ["application_id", "requirement_id"],
            ["application_requirements.application_id", "application_requirements.id"],
            ondelete="SET NULL",
            name="fk_docs_app_req",
        ),
        Index("idx_docs_app_status", "application_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    requirement_id: Mapped[Optional[str]] = mapped_column(String(96), nullable=True, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    file_name: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    storage_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="Uploaded", index=True)
    needs_re_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verified_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    verified_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reviewer_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    uploaded_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    extra_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DocumentVersion(Base):
    """Immutable document upload version history."""
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_number", name="uq_doc_versions_doc_ver"),
        ForeignKeyConstraint(
            ["organisation_id", "document_id"],
            ["application_documents.organisation_id", "application_documents.id"],
            ondelete="RESTRICT",
            name="fk_doc_versions_org_doc",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    document_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    file_name: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    storage_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class DocumentAnalysisResult(Base):
    __tablename__ = "document_analysis_results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "document_id"],
            ["application_documents.organisation_id", "application_documents.id"],
            ondelete="RESTRICT",
            name="fk_doc_analysis_org_doc",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    document_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    predicted_type: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    validation_status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    analysis_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class DocumentValidationHistory(Base):
    __tablename__ = "document_validation_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "document_id"],
            ["application_documents.organisation_id", "application_documents.id"],
            ondelete="RESTRICT",
            name="fk_doc_val_hist_org_doc",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    document_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    previous_status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    new_status: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ApplicationActivity(Base):
    """Immutable application timeline activity log."""
    __tablename__ = "application_activities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_app_activities_org_app",
        ),
        Index("idx_app_activities_app_ts", "application_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    activity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    metadata_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ApplicationRevision(Base):
    """Immutable application state revision history."""
    __tablename__ = "application_revisions"
    __table_args__ = (
        UniqueConstraint("application_id", "version", name="uq_app_revisions_app_ver"),
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_app_revisions_org_app",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    changed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    change_reason: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    snapshot_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ApplicationAiResearchHistory(Base):
    """Immutable AI regulatory research history per application."""
    __tablename__ = "application_ai_research_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_app_ai_research_org_app",
        ),
        Index("idx_app_ai_research_app_ts", "application_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    query: Mapped[str] = mapped_column(Text, nullable=False, default="")
    result_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ReviewerAssignment(Base):
    __tablename__ = "reviewer_assignments"
    __table_args__ = (
        Index("idx_rev_assign_rev_status", "reviewer_id", "status"),
        Index("idx_rev_assign_app_status", "application_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    reviewer_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("applications.id", ondelete="RESTRICT"), nullable=False
    )
    assigned_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    reassigned_from: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class RegulatoryScheme(Base):
    __tablename__ = "regulatory_schemes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scheme_type: Mapped[str] = mapped_column(String(64), nullable=False, default="PRODUCT_CERTIFICATION_SCHEME")
    official_scheme_name: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    verification_status: Mapped[str] = mapped_column(String(64), nullable=False, default="PENDING_VERIFICATION")
    air_conditional: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class RegulatorySource(Base):
    __tablename__ = "regulatory_sources"
    __table_args__ = (
        CheckConstraint(
            "verification_status IN ('VERIFIED', 'PENDING_VERIFICATION')",
            name="ck_reg_sources_verif_status",
        ),
    )

    source_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    document_title: Mapped[str] = mapped_column(String(300), nullable=False)
    document_category: Mapped[str] = mapped_column(String(100), nullable=False, default="regulatory_standard")
    official_source_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    issuing_authority: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    standard_or_qco_ref: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    effective_date: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    verification_status: Mapped[str] = mapped_column(String(64), nullable=False, default="PENDING_VERIFICATION", index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0")
    metadata_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class RegulatorySourceVersion(Base):
    __tablename__ = "regulatory_source_versions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("regulatory_sources.source_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    snapshot_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False)
    superseded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class RegulatorySnapshot(Base):
    """Immutable historical regulatory evaluation snapshot."""
    __tablename__ = "regulatory_snapshots"
    __table_args__ = (
        UniqueConstraint("organisation_id", "snapshot_id", name="uq_reg_snaps_org_id"),
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_reg_snaps_org_app",
        ),
    )

    snapshot_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    standard_code: Mapped[str] = mapped_column(String(150), nullable=False)
    standard_title: Mapped[str] = mapped_column(String(300), nullable=False)
    certification_scheme: Mapped[str] = mapped_column(String(150), nullable=False)
    scheme_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    scheme_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    air_status: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_snapshot_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_versions_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    checklist_titles_json: Mapped[List[str]] = mapped_column(JSONType, nullable=False, default=list)
    reason: Mapped[str] = mapped_column(String(300), nullable=False, default="Initial application evaluation")
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class RegulatoryEvaluationHistory(Base):
    __tablename__ = "regulatory_evaluation_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "application_id"],
            ["applications.organisation_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_reg_eval_org_app",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "snapshot_id"],
            ["regulatory_snapshots.organisation_id", "regulatory_snapshots.snapshot_id"],
            ondelete="RESTRICT",
            name="fk_reg_eval_org_snap",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    organisation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    snapshot_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class RagConversation(Base):
    __tablename__ = "rag_conversations"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_rag_conv_user_id"),
        Index("idx_rag_conv_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    organisation_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("organisations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class RagMessage(Base):
    __tablename__ = "rag_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'system')", name="ck_rag_messages_role"),
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["rag_conversations.user_id", "rag_conversations.id"],
            ondelete="CASCADE",
            name="fk_rag_msg_user_conv",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("rag_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations_json: Mapped[List[Any]] = mapped_column(JSONType, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


# =============================================================================
# 4. Audit, Outbox & Quarantine (Tables 38-47)
# =============================================================================


class AuditActorLabel(Base):
    __tablename__ = "audit_actor_labels"

    actor_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_label: Mapped[str] = mapped_column(String(160), nullable=False)
    pseudonymised: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)


class AuditEvent(Base):
    """Independent legacy audit_store chain (10-field LEGACY_AUDIT_STORE_V1)."""
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("idx_pg_audit_ts", "created_epoch"),
        Index("idx_pg_audit_actor", "actor_id"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
    timestamp: Mapped[str] = mapped_column(String(64), nullable=False)
    created_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    target_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, default="SUCCESS")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    hash_version: Mapped[str] = mapped_column(String(32), nullable=False, default="LEGACY_AUDIT_STORE_V1")
    prev_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(128), nullable=False)


class BusinessAuditEvent(Base):
    __tablename__ = "business_audit_events"
    __table_args__ = (
        Index("idx_pg_biz_ts", "created_epoch"),
        Index("idx_pg_biz_actor", "actor_id"),
        Index("idx_pg_biz_app", "application_id"),
        Index("idx_pg_biz_org", "organisation_id"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False)
    event_category: Mapped[str] = mapped_column(String(32), nullable=False, default="BUSINESS")
    timestamp: Mapped[str] = mapped_column(String(64), nullable=False)
    created_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    organisation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    application_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    document_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    user_agent: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    change_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    before_state_json: Mapped[str] = mapped_column(Text, nullable=False, default="null")
    after_state_json: Mapped[str] = mapped_column(Text, nullable=False, default="null")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    retention_category: Mapped[str] = mapped_column(String(64), nullable=False, default="COMPLIANCE_7Y")
    hash_version: Mapped[str] = mapped_column(String(32), nullable=False, default="PG_CENTRAL_V1")
    prev_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(128), nullable=False)


class SecurityEvent(Base):
    __tablename__ = "security_events"
    __table_args__ = (
        Index("idx_pg_sec_ts", "created_epoch"),
        Index("idx_pg_sec_actor", "actor_id"),
        Index("idx_pg_sec_type", "event_type"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False)
    event_category: Mapped[str] = mapped_column(String(32), nullable=False, default="SECURITY")
    timestamp: Mapped[str] = mapped_column(String(64), nullable=False)
    created_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    application_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    document_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    user_agent: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    change_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    before_state_json: Mapped[str] = mapped_column(Text, nullable=False, default="null")
    after_state_json: Mapped[str] = mapped_column(Text, nullable=False, default="null")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    retention_category: Mapped[str] = mapped_column(String(64), nullable=False, default="SECURITY_7Y")
    hash_version: Mapped[str] = mapped_column(String(32), nullable=False, default="PG_CENTRAL_V1")
    prev_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(128), nullable=False)


class AuditChainCheckpoint(Base):
    __tablename__ = "audit_chain_checkpoints"
    __table_args__ = (
        CheckConstraint(
            "chain_identity IN ('AUDIT_EVENTS', 'BUSINESS_AUDIT', 'SECURITY_EVENTS')",
            name="ck_audit_checkpoints_chain",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chain_identity: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    last_archived_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_archived_event_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class AuditArchivedSegment(Base):
    __tablename__ = "audit_archived_segments"
    __table_args__ = (
        CheckConstraint(
            "chain_identity IN ('AUDIT_EVENTS', 'BUSINESS_AUDIT', 'SECURITY_EVENTS')",
            name="ck_audit_archived_chain",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    chain_identity: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    start_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    end_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    first_prev_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    last_event_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    segment_checksum: Mapped[str] = mapped_column(String(128), nullable=False)
    checkpoint_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("audit_chain_checkpoints.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, default="VERIFIED")


class SecurityAlert(Base):
    __tablename__ = "security_alerts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    alert_type: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    details_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    created_epoch: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    acknowledged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="OPEN", index=True)
    assigned_to: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class SecurityAlertHistory(Base):
    __tablename__ = "security_alert_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    alert_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("security_alerts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(32), nullable=False)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    assigned_to: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)


class SecurityNotification(Base):
    """8-state transactional outbox for security alert notifications."""
    __tablename__ = "security_notifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'ACCEPTED', 'DELIVERED', 'RETRY_SCHEDULED', 'FAILED', 'EXHAUSTED', 'DEAD_LETTER')",
            name="ck_sec_notif_status",
        ),
        Index("idx_sec_notif_alert_rec", "alert_id", "recipient", "status"),
        Index("idx_sec_notif_claim", "status", "next_retry_at"),
        Index(
            "uq_sec_notif_active_delivery",
            "alert_id",
            "recipient",
            "channel",
            unique=True,
            postgresql_where=text(
                "status IN ('PENDING', 'PROCESSING', 'RETRY_SCHEDULED', 'ACCEPTED', 'DELIVERED')"
            ),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    alert_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("security_alerts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    recipient: Mapped[str] = mapped_column(String(255), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="email")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", index=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_message_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    manual_requeue_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    accepted_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    delivered_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class UserNotification(Base):
    """Persistent, recipient-isolated in-app notifications for application and review workflows."""
    __tablename__ = "user_notifications"
    __table_args__ = (
        Index("ix_user_notifications_recipient_unread", "recipient_user_id", "is_read", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    recipient_user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    link_url: Mapped[str] = mapped_column(String(512), nullable=False, default="/dashboard")
    application_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    document_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    read_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class NotificationDelivery(Base):
    """Per-channel outbox & delivery state tracking for multi-channel notifications."""
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        CheckConstraint("priority IN ('critical', 'important', 'routine')", name="ck_notif_deliv_priority"),
        CheckConstraint(
            "channel IN ('in_app', 'email', 'whatsapp', 'desktop_foreground', 'web_push')",
            name="ck_notif_deliv_channel",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SENT_TO_PROVIDER', 'DELIVERED', 'RETRY_SCHEDULED', 'FAILED', 'PERMANENT_FAILURE')",
            name="ck_notif_deliv_status",
        ),
        Index("ix_notif_deliv_due", "status", "next_retry_at"),
        Index("ix_notif_deliv_recipient", "recipient_user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    notification_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("user_notifications.id", ondelete="CASCADE"), nullable=True
    )
    recipient_user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="important")
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_ref: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    provider_response_category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    failure_category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    payload_json: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class PushSubscription(Base):
    """Browser Web Push subscription per user device."""
    __tablename__ = "push_subscriptions"
    __table_args__ = (
        UniqueConstraint("user_id", "endpoint_hash", name="uq_push_sub_user_endpoint"),
        Index("ix_push_sub_user_active", "user_id", "active"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    p256dh: Mapped[str] = mapped_column(Text, nullable=False)
    auth: Mapped[str] = mapped_column(Text, nullable=False)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class MigrationQuarantine(Base):
    __tablename__ = "migration_quarantine"
    __table_args__ = (
        CheckConstraint(
            "reason_code IN ('ORPHAN_USER', 'ORPHAN_APP', 'AMBIGUOUS_ORG', 'MALFORMED_RECORD')",
            name="ck_migration_quarantine_reason",
        ),
        CheckConstraint("status IN ('OPEN', 'RESOLVED')", name="ck_migration_quarantine_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_store: Mapped[str] = mapped_column(String(64), nullable=False)
    source_table: Mapped[str] = mapped_column(String(64), nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(128), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    original_payload_json: Mapped[Dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="OPEN", index=True)
    resolved_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
