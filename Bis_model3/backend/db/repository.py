"""
ISense Stage 2.13: Transactional PostgreSQL Repository Layer.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import (
    AccountTombstone,
    Application,
    ApplicationActivity,
    ApplicationAiResearchHistory,
    ApplicationDocument,
    ApplicationRequirement,
    ApplicationRevision,
    AuditEvent,
    BusinessAuditEvent,
    DocumentAnalysisResult,
    DocumentValidationHistory,
    DocumentVersion,
    LegalHold,
    ManufacturerProfile,
    MigrationQuarantine,
    NotificationDelivery,
    Organisation,
    OrganisationMembership,
    PasswordResetToken,
    PushSubscription,
    RateLimitEvent,
    RegulatoryEvaluationHistory,
    RegulatoryScheme,
    RegulatorySnapshot,
    RegulatorySource,
    RegulatorySourceVersion,
    ReviewerAssignment,
    SecurityAlert,
    SecurityAlertHistory,
    SecurityEvent,
    SecurityNotification,
    User,
    UserNotification,
    UserSession,
)

GENESIS_HASH = "0" * 64

CHAIN_LOCK_KEYS = {
    "AUDIT_EVENTS": 1001,
    "AUDIT": 1001,
    "BUSINESS": 1002,
    "SECURITY": 1003,
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _acquire_chain_lock(session: Session, lock_key: int) -> None:
    """Acquire transaction-scoped advisory lock on PostgreSQL to serialize hash-chain appends."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})


def _compute_audit_store_event_hash(
    timestamp: str,
    actor_id: str,
    actor_role: str,
    category: str,
    action: str,
    target_type: str,
    target_id: str,
    outcome: str,
    metadata_json: str,
    prev_hash: str,
) -> str:
    """10-field LEGACY_AUDIT_STORE_V1 canonical hash for audit_events."""
    payload = "|".join([
        timestamp,
        actor_id,
        actor_role,
        category,
        action,
        target_type,
        target_id,
        outcome,
        metadata_json,
        prev_hash,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _compute_event_hash(
    event_id: str,
    event_type: str,
    event_category: str,
    timestamp: str,
    actor_id: str,
    actor_role: str,
    target_type: str,
    target_id: str,
    application_id: Optional[str],
    document_id: Optional[str],
    action: str,
    outcome: str,
    severity: str,
    correlation_id: str,
    change_summary: str,
    before_state_json: str,
    after_state_json: str,
    metadata_json: str,
    prev_hash: str,
) -> str:
    """19-field LEGACY_CENTRAL_V1 / PG_CENTRAL_V1 canonical hash for business_audit_events & security_events."""
    payload = "|".join([
        event_id,
        event_type,
        event_category,
        timestamp,
        str(actor_id),
        str(actor_role),
        str(target_type),
        str(target_id),
        str(application_id or ""),
        str(document_id or ""),
        str(action),
        str(outcome),
        str(severity),
        str(correlation_id),
        str(change_summary or ""),
        before_state_json,
        after_state_json,
        metadata_json,
        prev_hash,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PostgresRepository:
    """Authoritative transactional repository over PostgreSQL."""

    @staticmethod
    def set_rls_context_tx(
        session: Session,
        *,
        user_id: Optional[str] = None,
        role: Optional[str] = None,
        org_id: Optional[str] = None,
    ) -> None:
        """Set transaction-local PostgreSQL RLS GUCs (defence-in-depth; fail-closed when empty)."""
        if session.bind is None or session.bind.dialect.name != "postgresql":
            return
        session.execute(text("SELECT set_config('app.current_user_id', :v, true)"), {"v": (user_id or "").strip()})
        session.execute(text("SELECT set_config('app.current_role', :v, true)"), {"v": (role or "").strip()})
        session.execute(text("SELECT set_config('app.current_org_id', :v, true)"), {"v": (org_id or "").strip()})

    @staticmethod
    def record_audit_store_event_tx(
        session: Session,
        *,
        actor_id: str,
        actor_role: str = "system",
        category: str = "AUDIT",
        action: str,
        target_type: str = "system",
        target_id: str = "",
        outcome: str = "SUCCESS",
        metadata: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> str:
        """Append to the independent audit_events chain (lock 1001, 10-field LEGACY_AUDIT_STORE_V1)."""
        _acquire_chain_lock(session, CHAIN_LOCK_KEYS["AUDIT_EVENTS"])
        last_row = session.execute(
            select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(1)
        ).scalar_one_or_none()
        prev_hash = last_row.event_hash if last_row else GENESIS_HASH
        now_dt = _utcnow()
        now_iso = now_dt.isoformat()
        eid = f"aud-{secrets.token_hex(6)}"
        meta_payload = dict(metadata or {})
        meta_payload.setdefault("_category", category)
        meta_json = json.dumps(meta_payload, sort_keys=True)
        ev_hash = _compute_audit_store_event_hash(
            now_iso, actor_id, actor_role, category, action,
            target_type, str(target_id), outcome, meta_json, prev_hash,
        )
        row = AuditEvent(
            id=eid,
            idempotency_key=idempotency_key,
            timestamp=now_iso,
            created_epoch=time.time(),
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            outcome=outcome,
            metadata_json=meta_json,
            hash_version="LEGACY_AUDIT_STORE_V1",
            prev_hash=prev_hash,
            event_hash=ev_hash,
        )
        session.add(row)
        session.flush()
        return eid

    @staticmethod
    def record_audit_event_tx(
        session: Session,
        *,
        event_category: str,
        event_type: str,
        actor_id: str,
        actor_role: str,
        target_type: str,
        target_id: str,
        action: str,
        outcome: str = "SUCCESS",
        severity: str = "INFO",
        organisation_id: Optional[str] = None,
        application_id: Optional[str] = None,
        document_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        change_summary: str = "",
        before_state: Any = None,
        after_state: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        is_sec = event_category == "SECURITY"
        model = SecurityEvent if is_sec else BusinessAuditEvent
        lock_key = CHAIN_LOCK_KEYS["SECURITY" if is_sec else "BUSINESS"]
        _acquire_chain_lock(session, lock_key)
        last_row = session.execute(
            select(model).order_by(model.seq.desc()).limit(1)
        ).scalar_one_or_none()
        prev_hash = last_row.event_hash if last_row else GENESIS_HASH
        now_dt = _utcnow()
        now_iso = now_dt.isoformat()
        eid = f"evt-{secrets.token_hex(6)}"
        corr_id = correlation_id or f"corr-{uuid.uuid4().hex[:8]}"
        before_json = json.dumps(before_state, sort_keys=True) if before_state is not None else "null"
        after_json = json.dumps(after_state, sort_keys=True) if after_state is not None else "null"
        meta_json = json.dumps(metadata or {}, sort_keys=True)
        ev_hash = _compute_event_hash(
            eid, event_type, event_category, now_iso, actor_id, actor_role,
            target_type, target_id, application_id, document_id, action,
            outcome, severity, corr_id, change_summary, before_json,
            after_json, meta_json, prev_hash,
        )
        kwargs: Dict[str, Any] = {
            "event_id": eid,
            "event_type": event_type,
            "event_category": event_category,
            "timestamp": now_iso,
            "created_epoch": time.time(),
            "actor_id": actor_id,
            "actor_role": actor_role,
            "target_type": target_type,
            "target_id": target_id,
            "application_id": application_id,
            "document_id": document_id,
            "action": action,
            "outcome": outcome,
            "severity": severity,
            "source": "ADMIN" if actor_role in {"admin", "security_admin", "super_admin"} else "WEB",
            "correlation_id": corr_id,
            "change_summary": change_summary,
            "before_state_json": before_json,
            "after_state_json": after_json,
            "metadata_json": meta_json,
            "hash_version": "PG_CENTRAL_V1",
            "prev_hash": prev_hash,
            "event_hash": ev_hash,
        }
        if not is_sec and organisation_id is not None:
            kwargs["organisation_id"] = organisation_id
        row = model(**kwargs)
        session.add(row)
        session.flush()
        return eid

    @staticmethod
    def verify_hash_chain(session: Session, event_category: str = "BUSINESS") -> Dict[str, Any]:
        cat_upper = (event_category or "BUSINESS").upper()
        if cat_upper in {"AUDIT", "AUDIT_EVENTS"}:
            rows = session.execute(select(AuditEvent).order_by(AuditEvent.seq.asc())).scalars().all()
            if not rows:
                return {"valid": True, "checked": 0, "brokenAtSeq": None}
            prev = GENESIS_HASH
            for idx, r in enumerate(rows):
                if r.prev_hash != prev:
                    return {"valid": False, "checked": idx + 1, "brokenAtSeq": r.seq}
                try:
                    meta = json.loads(r.metadata_json or "{}")
                except Exception:
                    meta = {}
                if isinstance(meta, dict) and "_category" in meta:
                    computed = _compute_audit_store_event_hash(
                        r.timestamp, r.actor_id, r.actor_role, str(meta["_category"]),
                        r.action, r.target_type, r.target_id, r.outcome,
                        r.metadata_json, r.prev_hash,
                    )
                    if computed != r.event_hash:
                        return {"valid": False, "checked": idx + 1, "brokenAtSeq": r.seq}
                prev = r.event_hash
            return {"valid": True, "checked": len(rows), "brokenAtSeq": None}

        model = SecurityEvent if cat_upper == "SECURITY" else BusinessAuditEvent
        rows = session.execute(select(model).order_by(model.seq.asc())).scalars().all()
        if not rows:
            return {"valid": True, "checked": 0, "brokenAtSeq": None}
        valid_genesis = {GENESIS_HASH, "GENESIS", "GENESIS_BUSINESS", "GENESIS_SECURITY"}
        prev = rows[0].prev_hash
        if prev not in valid_genesis:
            return {"valid": False, "checked": 1, "brokenAtSeq": rows[0].seq}
        for idx, r in enumerate(rows):
            if r.prev_hash != prev:
                return {"valid": False, "checked": idx + 1, "brokenAtSeq": r.seq}
            computed = _compute_event_hash(
                r.event_id, r.event_type, r.event_category, r.timestamp,
                r.actor_id, r.actor_role, r.target_type, r.target_id,
                r.application_id, r.document_id, r.action, r.outcome,
                r.severity, r.correlation_id, r.change_summary,
                r.before_state_json, r.after_state_json, r.metadata_json, r.prev_hash,
            )
            if computed != r.event_hash:
                return {"valid": False, "checked": idx + 1, "brokenAtSeq": r.seq}
            prev = r.event_hash
        return {"valid": True, "checked": len(rows), "brokenAtSeq": None}

    @staticmethod
    def suspend_user_tx(
        session: Session,
        *,
        user_id: str,
        actor_id: str,
        actor_role: str,
        reason: str,
    ) -> Tuple[User, int]:
        user = session.execute(
            select(User).where(User.id == user_id).with_for_update()
        ).scalar_one_or_none()
        if not user:
            raise KeyError("User not found")
        if user.role == "super_admin":
            active_supers = session.execute(
                select(func.count()).select_from(User).where(User.role == "super_admin", User.account_status == "active")
            ).scalar_one()
            if int(active_supers) <= 1:
                raise ValueError("LAST_SUPER_ADMIN")

        user.account_status = "suspended"
        user.suspended_at = _utcnow()
        user.suspended_by = actor_id
        user.suspension_reason = reason
        user.version += 1

        res = session.execute(
            update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked == False).values(revoked=True)
        )
        revoked_count = int(res.rowcount or 0)
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="SECURITY",
            event_type="user_suspended",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="user",
            target_id=user_id,
            action="user_suspended",
            severity="HIGH",
            change_summary=f"Suspended user {user_id}",
            metadata={"reason": reason, "revokedSessions": revoked_count},
        )
        return user, revoked_count

    @staticmethod
    def reactivate_user_tx(
        session: Session,
        *,
        user_id: str,
        actor_id: str,
        actor_role: str,
        reason: str,
    ) -> User:
        tomb = session.execute(
            select(AccountTombstone).where(AccountTombstone.user_id == user_id)
        ).scalar_one_or_none()
        if tomb:
            raise ValueError("TOMBSTONED")
        user = session.execute(
            select(User).where(User.id == user_id).with_for_update()
        ).scalar_one_or_none()
        if not user:
            raise KeyError("User not found")
        user.account_status = "active"
        user.suspended_at = None
        user.suspended_by = None
        user.suspension_reason = None
        user.version += 1
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="SECURITY",
            event_type="user_reactivated",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="user",
            target_id=user_id,
            action="user_reactivated",
            severity="MEDIUM",
            change_summary=f"Reactivated user {user_id}",
            metadata={"reason": reason},
        )
        return user

    @staticmethod
    def change_role_tx(
        session: Session,
        *,
        user_id: str,
        new_role: str,
        new_user_type: str,
        actor_id: str,
        actor_role: str,
        reason: str,
    ) -> Tuple[User, int]:
        user = session.execute(
            select(User).where(User.id == user_id).with_for_update()
        ).scalar_one_or_none()
        if not user:
            raise KeyError("User not found")
        if user.role == "super_admin" and new_role != "super_admin":
            active_supers = session.execute(
                select(func.count()).select_from(User).where(User.role == "super_admin", User.account_status == "active")
            ).scalar_one()
            if int(active_supers) <= 1:
                raise ValueError("LAST_SUPER_ADMIN")

        prev_role = user.role
        user.role = new_role
        user.user_type = new_user_type
        user.role_changed_by = actor_id
        user.role_changed_at = _utcnow()
        user.version += 1

        res = session.execute(
            update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked == False).values(revoked=True)
        )
        revoked_count = int(res.rowcount or 0)
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="SECURITY",
            event_type="admin_role_changed" if new_role in {"admin", "security_admin", "super_admin"} else "role_changed",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="user",
            target_id=user_id,
            action="role_changed",
            severity="HIGH",
            change_summary=f"Changed role from {prev_role} to {new_role}",
            metadata={"previousRole": prev_role, "newRole": new_role, "reason": reason, "revokedSessions": revoked_count},
        )
        return user, revoked_count

    @staticmethod
    def reassign_reviewer_tx(
        session: Session,
        *,
        assignment_id: str,
        new_reviewer_id: str,
        actor_id: str,
        actor_role: str,
        note: Optional[str] = None,
    ) -> ReviewerAssignment:
        existing = session.execute(
            select(ReviewerAssignment).where(
                ReviewerAssignment.id == assignment_id, ReviewerAssignment.status == "active"
            ).with_for_update()
        ).scalar_one_or_none()
        if not existing:
            raise KeyError("Active assignment not found")
        new_rev = session.execute(
            select(User).where(User.id == new_reviewer_id)
        ).scalar_one_or_none()
        if not new_rev or new_rev.role != "reviewer" or new_rev.account_status != "active":
            raise ValueError("INVALID_REVIEWER")

        prev_rev_id = existing.reviewer_id
        existing.status = "reassigned"
        existing.ended_at = _utcnow()

        new_asg = ReviewerAssignment(
            id=f"asg-{uuid.uuid4().hex[:8]}",
            reviewer_id=new_reviewer_id,
            application_id=existing.application_id,
            assigned_by=actor_id,
            status="active",
            reassigned_from=assignment_id,
            note=note,
        )
        session.add(new_asg)
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="BUSINESS",
            event_type="reviewer_reassigned",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="application",
            target_id=existing.application_id,
            application_id=existing.application_id,
            action="reviewer_reassigned",
            change_summary=f"Reassigned {existing.application_id} from {prev_rev_id} to {new_reviewer_id}",
            metadata={"previousReviewerId": prev_rev_id, "newReviewerId": new_reviewer_id},
        )
        return new_asg

    @staticmethod
    def update_application_optimistic_tx(
        session: Session,
        *,
        app_id: str,
        expected_version: int,
        updates: Dict[str, Any],
        actor_id: str,
        actor_role: str,
    ) -> Application:
        app_row = session.execute(
            select(Application).where(Application.id == app_id).with_for_update()
        ).scalar_one_or_none()
        if not app_row:
            raise KeyError("Application not found")
        if app_row.version != expected_version:
            raise ValueError("VERSION_CONFLICT")
        for k, v in updates.items():
            if hasattr(app_row, k):
                setattr(app_row, k, v)
        app_row.version += 1
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="BUSINESS",
            event_type="application_edited",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="application",
            target_id=app_id,
            application_id=app_id,
            action="application_edited",
            change_summary=f"Updated application {app_id} to v{app_row.version}",
        )
        return app_row

    @staticmethod
    def re_evaluate_application_tx(
        session: Session,
        *,
        app_id: str,
        standard_code: str,
        standard_title: str,
        certification_scheme: str,
        scheme_id: Optional[str],
        scheme_version: Optional[int],
        air_status: str,
        source_versions: Dict[str, Any],
        checklist_titles: List[str],
        actor_id: str,
        actor_role: str,
        reason: str,
    ) -> RegulatorySnapshot:
        app_row = session.execute(
            select(Application).where(Application.id == app_id).with_for_update()
        ).scalar_one_or_none()
        if not app_row:
            raise KeyError("Application not found")

        prev_snap = session.execute(
            select(RegulatorySnapshot)
            .where(RegulatorySnapshot.application_id == app_id)
            .order_by(RegulatorySnapshot.captured_at.desc())
            .limit(1)
        ).scalar_one_or_none()

        new_snap = RegulatorySnapshot(
            snapshot_id=f"snap-{uuid.uuid4().hex[:8]}",
            organisation_id=app_row.organisation_id,
            application_id=app_id,
            standard_code=standard_code,
            standard_title=standard_title,
            certification_scheme=certification_scheme,
            scheme_id=scheme_id,
            scheme_version=scheme_version,
            air_status=air_status,
            previous_snapshot_id=prev_snap.snapshot_id if prev_snap else None,
            source_versions_json=source_versions,
            checklist_titles_json=checklist_titles,
            reason=reason,
        )
        session.add(new_snap)
        session.flush()
        session.add(
            RegulatoryEvaluationHistory(
                organisation_id=app_row.organisation_id,
                application_id=app_id,
                snapshot_id=new_snap.snapshot_id,
                actor_id=actor_id,
                reason=reason,
            )
        )
        app_row.standard_code = standard_code
        app_row.standard_title = standard_title
        app_row.version += 1
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="BUSINESS",
            event_type="application_re_evaluated",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="application",
            target_id=app_id,
            application_id=app_id,
            action="application_re_evaluated",
            change_summary=f"Re-evaluated {app_id} (new snapshot {new_snap.snapshot_id})",
            metadata={"previousSnapshotId": prev_snap.snapshot_id if prev_snap else None, "newSnapshotId": new_snap.snapshot_id},
        )
        return new_snap

    @staticmethod
    def transition_alert_tx(
        session: Session,
        *,
        alert_id: str,
        action: str,
        actor_id: str,
        actor_role: str,
        note: Optional[str] = None,
        assigned_to: Optional[str] = None,
        expected_version: Optional[int] = None,
        enqueue_recipient: Optional[str] = None,
    ) -> SecurityAlert:
        alert = session.execute(
            select(SecurityAlert).where(SecurityAlert.id == alert_id).with_for_update()
        ).scalar_one_or_none()
        if not alert:
            raise KeyError("Security alert not found")
        if expected_version is not None and alert.version != expected_version:
            raise ValueError("VERSION_CONFLICT")

        prev_status = alert.status
        if action == "acknowledge":
            alert.acknowledged = True
            if alert.status == "OPEN":
                alert.status = "ACKNOWLEDGED"
        elif action == "assign":
            alert.assigned_to = assigned_to
        elif action == "resolve":
            alert.status = "RESOLVED"
            alert.resolution_note = note
            alert.resolved_at = _utcnow().isoformat()
        elif action == "reopen":
            alert.status = "OPEN"
            alert.resolved_at = None
        alert.version += 1

        session.add(
            SecurityAlertHistory(
                alert_id=alert_id,
                action=action,
                actor_id=actor_id,
                previous_status=prev_status,
                new_status=alert.status,
                assigned_to=alert.assigned_to,
                note=note,
                version=alert.version,
                created_at=_utcnow().isoformat(),
            )
        )
        if enqueue_recipient:
            PostgresRepository.enqueue_security_notification_tx(
                session,
                alert_id=alert_id,
                recipient=enqueue_recipient,
                channel="email",
            )
        PostgresRepository.record_audit_event_tx(
            session,
            event_category="SECURITY",
            event_type=f"security_alert_{action}",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="security_alert",
            target_id=alert_id,
            action=f"security_alert_{action}",
            severity="INFO",
            change_summary=f"Alert {alert_id} {action} -> {alert.status}",
        )
        return alert

    @staticmethod
    def create_password_reset_token_tx(
        session: Session,
        *,
        token_hash: str,
        user_id: str,
        expires_at: datetime,
    ) -> PasswordResetToken:
        """Invalidate prior unconsumed reset tokens for user_id and insert a new one."""
        now = _utcnow()
        session.execute(
            update(PasswordResetToken)
            .where(
                PasswordResetToken.user_id == user_id,
                PasswordResetToken.consumed_at.is_(None),
            )
            .values(consumed_at=now)
        )
        row = PasswordResetToken(
            token_hash=token_hash,
            user_id=user_id,
            expires_at=expires_at,
            consumed_at=None,
            created_at=now,
        )
        session.add(row)
        session.flush()
        return row

    @staticmethod
    def consume_password_reset_token_tx(
        session: Session,
        *,
        token_hash: str,
    ) -> Optional[str]:
        """Atomically consume a valid, unexpired password-reset token and return user_id."""
        now = _utcnow()
        stmt = (
            update(PasswordResetToken)
            .where(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.consumed_at.is_(None),
                PasswordResetToken.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(PasswordResetToken.user_id)
        )
        return session.execute(stmt).scalar_one_or_none()

    @staticmethod
    def compute_notification_backoff_seconds(
        attempts: int,
        base_seconds: int = 30,
        max_seconds: int = 1800,
    ) -> int:
        return min(max_seconds, base_seconds * (2 ** max(0, attempts - 1)))

    @staticmethod
    def enqueue_security_notification_tx(
        session: Session,
        *,
        alert_id: str,
        recipient: str,
        channel: str = "email",
        idempotency_key: Optional[str] = None,
        max_attempts: int = 3,
        return_none_if_exists: bool = False,
    ) -> Optional[SecurityNotification]:
        active_states = ["PENDING", "PROCESSING", "RETRY_SCHEDULED", "ACCEPTED", "DELIVERED"]
        existing = session.execute(
            select(SecurityNotification).where(
                SecurityNotification.alert_id == alert_id,
                SecurityNotification.recipient == recipient,
                SecurityNotification.channel == channel,
                SecurityNotification.status.in_(active_states),
            )
        ).scalar_one_or_none()
        if existing:
            return None if return_none_if_exists else existing
        row = SecurityNotification(
            id=f"ntf-{secrets.token_hex(6)}",
            alert_id=alert_id,
            recipient=recipient,
            channel=channel,
            status="PENDING",
            idempotency_key=idempotency_key or f"idem-{alert_id}-{recipient}-{channel}-{secrets.token_hex(4)}",
            attempts=0,
            max_attempts=max_attempts,
            created_at=_utcnow().isoformat(),
        )
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
            return row
        except IntegrityError:
            existing = session.execute(
                select(SecurityNotification).where(
                    SecurityNotification.alert_id == alert_id,
                    SecurityNotification.recipient == recipient,
                    SecurityNotification.channel == channel,
                    SecurityNotification.status.in_(active_states),
                )
            ).scalar_one_or_none()
            if existing:
                return None if return_none_if_exists else existing
            raise

    @staticmethod
    def claim_security_notifications_tx(
        session: Session,
        *,
        worker_id: str,
        batch_size: int = 10,
        lease_seconds: int = 120,
    ) -> List[SecurityNotification]:
        """Claim due PENDING/RETRY_SCHEDULED notifications using FOR UPDATE SKIP LOCKED."""
        now = _utcnow()
        stmt = (
            select(SecurityNotification)
            .where(
                SecurityNotification.status.in_(["PENDING", "RETRY_SCHEDULED"]),
                or_(
                    SecurityNotification.next_retry_at.is_(None),
                    SecurityNotification.next_retry_at <= now,
                ),
                or_(
                    SecurityNotification.lease_expires_at.is_(None),
                    SecurityNotification.lease_expires_at <= now,
                ),
            )
            .order_by(SecurityNotification.created_at.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        rows = list(session.execute(stmt).scalars().all())
        lease_until = now + timedelta(seconds=lease_seconds)
        for row in rows:
            row.status = "PROCESSING"
            row.locked_by = worker_id
            row.lease_expires_at = lease_until
            row.attempts += 1
        session.flush()
        return rows

    @staticmethod
    def recover_expired_notification_leases_tx(session: Session) -> int:
        """Recover stuck PROCESSING notifications whose worker lease has expired."""
        now = _utcnow()
        rows = list(
            session.execute(
                select(SecurityNotification)
                .where(
                    SecurityNotification.status == "PROCESSING",
                    SecurityNotification.lease_expires_at.is_not(None),
                    SecurityNotification.lease_expires_at <= now,
                )
                .with_for_update(skip_locked=True)
            )
            .scalars()
            .all()
        )
        recovered = 0
        for row in rows:
            row.locked_by = None
            row.lease_expires_at = None
            if row.attempts >= row.max_attempts:
                row.status = "EXHAUSTED"
                row.last_error = "Worker lease expired after max attempts"
            else:
                delay = PostgresRepository.compute_notification_backoff_seconds(row.attempts)
                row.status = "RETRY_SCHEDULED"
                row.next_retry_at = now + timedelta(seconds=delay)
                row.last_error = "Worker lease expired"
            recovered += 1
        session.flush()
        return recovered

    @staticmethod
    def mark_notification_accepted_tx(
        session: Session,
        *,
        notification_id: str,
        provider_message_id: Optional[str] = None,
    ) -> SecurityNotification:
        row = session.execute(
            select(SecurityNotification).where(SecurityNotification.id == notification_id).with_for_update()
        ).scalar_one_or_none()
        if not row:
            raise KeyError("Notification not found")
        row.status = "ACCEPTED"
        row.locked_by = None
        row.lease_expires_at = None
        row.accepted_at = _utcnow().isoformat()
        if provider_message_id:
            row.provider_message_id = provider_message_id
        session.flush()
        return row

    @staticmethod
    def mark_notification_delivered_tx(
        session: Session,
        *,
        notification_id: str,
        provider_message_id: Optional[str] = None,
    ) -> SecurityNotification:
        row = session.execute(
            select(SecurityNotification).where(SecurityNotification.id == notification_id).with_for_update()
        ).scalar_one_or_none()
        if not row:
            raise KeyError("Notification not found")
        row.status = "DELIVERED"
        row.locked_by = None
        row.lease_expires_at = None
        row.delivered_at = _utcnow().isoformat()
        if provider_message_id:
            row.provider_message_id = provider_message_id
        session.flush()
        return row

    @staticmethod
    def mark_notification_failed_tx(
        session: Session,
        *,
        notification_id: str,
        error_message: str,
        permanent: bool = False,
    ) -> SecurityNotification:
        now = _utcnow()
        row = session.execute(
            select(SecurityNotification).where(SecurityNotification.id == notification_id).with_for_update()
        ).scalar_one_or_none()
        if not row:
            raise KeyError("Notification not found")
        row.locked_by = None
        row.lease_expires_at = None
        row.last_error = (error_message or "")[:255]
        if permanent:
            row.status = "DEAD_LETTER"
            row.next_retry_at = None
        elif row.attempts >= row.max_attempts:
            row.status = "EXHAUSTED"
            row.next_retry_at = None
        else:
            delay = PostgresRepository.compute_notification_backoff_seconds(row.attempts)
            row.status = "RETRY_SCHEDULED"
            row.next_retry_at = now + timedelta(seconds=delay)
        session.flush()
        return row

    @staticmethod
    def archive_audit_segment_tx(
        session: Session,
        *,
        chain_identity: str,
        cutoff_seq: int,
        segment_id: str,
    ) -> Dict[str, Any]:
        """Execute controlled PostgreSQL audit archival via SECURITY DEFINER function."""
        row = session.execute(
            text(
                "SELECT archived_count, checkpoint_id, start_seq, end_seq, "
                "first_prev_hash, last_event_hash, segment_checksum "
                "FROM public.archive_audit_segment_fn(:chain_identity, :cutoff_seq, :segment_id)"
            ),
            {"chain_identity": chain_identity, "cutoff_seq": int(cutoff_seq), "segment_id": segment_id},
        ).mappings().one()
        return {
            "chainIdentity": chain_identity,
            "cutoffSeq": int(cutoff_seq),
            "segmentId": segment_id,
            "archivedCount": int(row["archived_count"]),
            "checkpointId": int(row["checkpoint_id"]),
            "startSeq": int(row["start_seq"]),
            "endSeq": int(row["end_seq"]),
            "firstPrevHash": row["first_prev_hash"],
            "lastEventHash": row["last_event_hash"],
            "segmentChecksum": row["segment_checksum"],
        }

    # ------------------------------------------------------------------
    # Runtime State Cutover & Rate Limiting (Stage 2.13 Cutover)
    # ------------------------------------------------------------------

    _runtime_sync_lock = threading.RLock()
    _synced_runtime_ids: Dict[str, Set[str]] = {
        "users": set(),
        "applications": set(),
        "requirements": set(),
        "documents": set(),
        "activities": set(),
        "sessions": set(),
        "revisions": set(),
        "ai_research": set(),
        "assignments": set(),
        "schemes": set(),
    }

    @staticmethod
    def _normalize_pg_role(user_dict: Dict[str, Any]) -> str:
        raw = str(user_dict.get("role") or user_dict.get("userType") or "manufacturer").strip().lower()
        if raw in {"manufacturer", "reviewer", "admin", "security_admin", "super_admin"}:
            return raw
        if raw in {"user", "applicant"}:
            return "manufacturer"
        return "manufacturer"

    @staticmethod
    def _parse_dt_or_now(val: Any) -> datetime:
        if isinstance(val, datetime):
            return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        if isinstance(val, (int, float)):
            return datetime.fromtimestamp(float(val), tz=timezone.utc)
        if isinstance(val, str) and val.strip():
            s = val.strip()
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        return _utcnow()

    @staticmethod
    def _dt_to_iso(dt: Optional[datetime]) -> Optional[str]:
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z")

    @staticmethod
    def check_and_record_rate_limit_tx(
        session: Session,
        *,
        scope: str,
        keys_with_limits: List[Tuple[str, int]],
        window_seconds: int,
    ) -> bool:
        """Atomically prune expired rate-limit events, check limits, and record hits in PostgreSQL."""
        now = _utcnow()
        cutoff = now - timedelta(seconds=window_seconds)
        session.execute(
            delete(RateLimitEvent).where(
                RateLimitEvent.scope == scope,
                RateLimitEvent.created_at <= cutoff,
            )
        )
        for scope_key, limit in keys_with_limits:
            cnt = session.execute(
                select(func.count())
                .select_from(RateLimitEvent)
                .where(
                    RateLimitEvent.scope == scope,
                    RateLimitEvent.scope_key == scope_key,
                    RateLimitEvent.created_at > cutoff,
                )
            ).scalar_one()
            if int(cnt) >= int(limit):
                return False
        for scope_key, _ in keys_with_limits:
            session.add(RateLimitEvent(scope=scope, scope_key=scope_key, created_at=now))
        session.flush()
        return True

    @classmethod
    def _user_to_dict(cls, u: User, profile: Optional[ManufacturerProfile] = None) -> Dict[str, Any]:
        d: Dict[str, Any] = dict(u.extra_json or {})
        d["id"] = u.id
        d["fullName"] = u.full_name
        d["email"] = u.email
        d["passwordHash"] = u.password_hash
        if u.phone is not None:
            d["phone"] = u.phone
        elif "phone" not in d:
            d["phone"] = None
        d["userType"] = u.user_type
        d["role"] = u.role
        if u.organisation is not None:
            d["organisation"] = u.organisation
        d["emailVerified"] = bool(u.email_verified)
        d["whatsappVerified"] = bool(u.whatsapp_verified)
        d["accountStatus"] = u.account_status
        if u.suspended_at is not None:
            d["suspendedAt"] = cls._dt_to_iso(u.suspended_at)
        if u.suspended_by is not None:
            d["suspendedBy"] = u.suspended_by
        if u.suspension_reason is not None:
            d["suspensionReason"] = u.suspension_reason
        if u.role_changed_by is not None:
            d["roleChangedBy"] = u.role_changed_by
        if u.role_changed_at is not None:
            d["roleChangedAt"] = cls._dt_to_iso(u.role_changed_at)
        if u.preferences_json:
            d["preferences"] = dict(u.preferences_json)
        elif "preferences" not in d:
            d["preferences"] = {}
        if profile is not None:
            d.setdefault("applicantCountry", profile.applicant_country)
            d.setdefault("countryOfManufacture", profile.country_of_manufacture)
            if profile.factory_location is not None:
                d.setdefault("factoryLocation", profile.factory_location)
            d.setdefault("companyReviewRequired", bool(profile.company_review_required))
        d.setdefault("createdAt", cls._dt_to_iso(u.created_at))
        return d

    @classmethod
    def _app_to_dict(cls, a: Application, snapshot: Optional[RegulatorySnapshot] = None) -> Dict[str, Any]:
        d: Dict[str, Any] = dict(a.extra_json or {})
        d["id"] = a.id
        d["userId"] = a.user_id or a.created_by_user_id
        d["organisationId"] = a.organisation_id
        d["productName"] = a.product_name
        d["productCategory"] = a.product_category
        if a.manufacturer is not None:
            d["manufacturer"] = a.manufacturer
        if a.model_number is not None:
            d["modelNumber"] = a.model_number
        if a.country_of_origin is not None:
            d["countryOfOrigin"] = a.country_of_origin
        if a.country_of_manufacture is not None:
            d["countryOfManufacture"] = a.country_of_manufacture
        d["certificationScheme"] = a.certification_scheme
        d["standardCode"] = a.standard_code
        d["standardTitle"] = a.standard_title
        d["status"] = a.status
        d["progress"] = int(a.progress)
        d["currentStage"] = a.current_stage
        if a.description is not None:
            d["description"] = a.description
        if a.regulatory_profile_json:
            d["regulatoryProfile"] = dict(a.regulatory_profile_json)
        d["version"] = int(a.version)
        d.setdefault("createdAt", cls._dt_to_iso(a.created_at))
        d.setdefault("updatedAt", cls._dt_to_iso(a.updated_at))
        if snapshot is not None and "regulatorySnapshot" not in d:
            d["regulatorySnapshot"] = {
                "snapshotId": snapshot.snapshot_id,
                "standardCode": snapshot.standard_code,
                "standardTitle": snapshot.standard_title,
                "certificationScheme": snapshot.certification_scheme,
                "schemeId": snapshot.scheme_id,
                "schemeVersion": snapshot.scheme_version,
                "airStatus": snapshot.air_status,
                "previousSnapshotId": snapshot.previous_snapshot_id,
                "sourceVersions": dict(snapshot.source_versions_json or {}),
                "checklistTitles": list(snapshot.checklist_titles_json or []),
                "reason": snapshot.reason,
                "capturedAt": cls._dt_to_iso(snapshot.captured_at),
            }
        return d

    @classmethod
    def _req_to_dict(cls, r: ApplicationRequirement) -> Dict[str, Any]:
        d: Dict[str, Any] = dict(r.extra_json or {})
        d["id"] = r.id
        d["applicationId"] = r.application_id
        d["title"] = r.title
        if r.description is not None:
            d["description"] = r.description
        d["status"] = r.status
        d["documentStatus"] = r.document_status
        d["verificationStatus"] = r.verification_status
        if r.source is not None:
            d["source"] = r.source
        if r.section_ref is not None:
            d["sectionRef"] = r.section_ref
        return d

    @classmethod
    def _doc_to_dict(cls, doc: ApplicationDocument) -> Dict[str, Any]:
        d: Dict[str, Any] = dict(doc.extra_json or {})
        d["id"] = doc.id
        d["applicationId"] = doc.application_id
        if doc.requirement_id is not None:
            d["requirementId"] = doc.requirement_id
        if doc.user_id is not None:
            d["userId"] = doc.user_id
        d["name"] = doc.name
        d["fileName"] = doc.file_name
        if doc.storage_path is not None:
            d["storagePath"] = doc.storage_path
        if doc.sha256 is not None:
            d["sha256"] = doc.sha256
        d["fileSizeBytes"] = int(doc.file_size_bytes)
        d["status"] = doc.status
        d["needsReReview"] = bool(doc.needs_re_review)
        if doc.verified_by is not None:
            d["verifiedBy"] = doc.verified_by
        if doc.verified_at is not None:
            d["verifiedAt"] = doc.verified_at
        if doc.reviewer_notes is not None:
            d["reviewerNotes"] = doc.reviewer_notes
        d["uploadedAt"] = doc.uploaded_at
        return d

    @classmethod
    def load_runtime_state(
        cls,
        session: Session,
        *,
        default_users: Dict[str, Dict[str, Any]],
        default_applications: List[Dict[str, Any]],
        default_requirements: Dict[str, List[Dict[str, Any]]],
        default_documents: List[Dict[str, Any]],
        default_activities: List[Dict[str, Any]],
        default_schemes: List[Dict[str, Any]],
    ) -> Tuple[
        Dict[str, Dict[str, Any]],
        List[Dict[str, Any]],
        Dict[str, List[Dict[str, Any]]],
        List[Dict[str, Any]],
        List[Dict[str, Any]],
        Dict[str, str],
        Dict[str, List[Dict[str, Any]]],
        Dict[str, List[Dict[str, Any]]],
        List[Dict[str, Any]],
        List[Dict[str, Any]],
        List[Dict[str, Any]],
    ]:
        """Load authoritative runtime state from PostgreSQL (never reading isense_db.json)."""
        existing_users = session.execute(select(User)).scalars().all()
        db_was_empty = len(existing_users) == 0

        if db_was_empty:
            # Fresh PostgreSQL database: seed default demo state once
            for uid, u in default_users.items():
                cls._upsert_user_graph(session, uid, u)
            session.flush()
            for a in default_applications:
                cls._upsert_application(session, a, users_db=default_users)
            session.flush()
            for aid, rlist in default_requirements.items():
                for r in rlist:
                    cls._upsert_requirement(session, aid, r)
            session.flush()
            for d in default_documents:
                cls._upsert_document(session, d)
            session.flush()
            for act in default_activities:
                cls._upsert_activity(session, act)
            session.flush()
        else:
            # Ensure default seeded users exist unless tombstoned
            tombstoned = set(session.execute(select(AccountTombstone.user_id)).scalars().all())
            existing_ids = {u.id for u in existing_users}
            for uid, u in default_users.items():
                if uid not in existing_ids and uid not in tombstoned:
                    cls._upsert_user_graph(session, uid, u)
            session.flush()

        # Reload all active users & profiles
        tombstoned_ids = set(session.execute(select(AccountTombstone.user_id)).scalars().all())
        profiles_by_uid = {
            p.user_id: p
            for p in session.execute(select(ManufacturerProfile)).scalars().all()
            if p.user_id
        }
        users_db: Dict[str, Dict[str, Any]] = {}
        for u in session.execute(select(User)).scalars().all():
            if u.id in tombstoned_ids or u.account_status == "deleted":
                continue
            users_db[u.id] = cls._user_to_dict(u, profiles_by_uid.get(u.id))

        # Active sessions
        sessions_db: Dict[str, str] = {}
        for sess in session.execute(select(UserSession).where(UserSession.revoked == False)).scalars().all():
            if sess.user_id in users_db:
                sessions_db[sess.jti] = sess.user_id

        # Regulatory schemes (merge with DEFAULT_BIS_SCHEMES metadata)
        scheme_rows = session.execute(select(RegulatoryScheme)).scalars().all()
        if not scheme_rows:
            merged_schemes = [dict(s) for s in default_schemes]
            for sc in merged_schemes:
                cls._upsert_scheme(session, sc)
            session.flush()
        else:
            loaded_schemes = []
            for sc_row in scheme_rows:
                meta = dict(sc_row.metadata_json or {})
                meta["id"] = sc_row.id
                meta["schemeType"] = sc_row.scheme_type
                meta["officialSchemeName"] = sc_row.official_scheme_name
                meta["name"] = sc_row.name
                meta["code"] = sc_row.code
                meta["active"] = bool(sc_row.active)
                meta["verificationStatus"] = sc_row.verification_status
                if sc_row.air_conditional is not None:
                    meta["airConditional"] = sc_row.air_conditional
                meta["version"] = int(sc_row.version)
                loaded_schemes.append(meta)
            by_id = {s["id"]: s for s in loaded_schemes if s.get("id")}
            merged_schemes = []
            for d_s in default_schemes:
                cur = by_id.pop(d_s["id"], None)
                if cur:
                    merged = dict(cur)
                    for meta_k in (
                        "schemeType", "officialSchemeName", "underlyingScheme",
                        "foreignPathway", "airRule", "regulatorySourceRefs", "retrievedAt",
                    ):
                        merged[meta_k] = d_s.get(meta_k)
                    if d_s["id"] == "scheme_i_isi" and cur.get("foreignApplicable") is False:
                        merged["foreignApplicable"] = d_s["foreignApplicable"]
                    merged.setdefault("verificationStatus", d_s["verificationStatus"])
                    merged_schemes.append(merged)
                else:
                    merged_schemes.append(dict(d_s))
            merged_schemes.extend(by_id.values())

        # Latest snapshot per application
        latest_snaps: Dict[str, RegulatorySnapshot] = {}
        for snap in session.execute(
            select(RegulatorySnapshot).order_by(RegulatorySnapshot.captured_at.asc())
        ).scalars().all():
            latest_snaps[snap.application_id] = snap

        applications_db: List[Dict[str, Any]] = [
            cls._app_to_dict(a, latest_snaps.get(a.id))
            for a in session.execute(select(Application).order_by(Application.created_at.asc())).scalars().all()
        ]

        requirements_db: Dict[str, List[Dict[str, Any]]] = {}
        req_rows = session.execute(select(ApplicationRequirement)).scalars().all()
        for r in req_rows:
            requirements_db.setdefault(r.application_id, []).append(cls._req_to_dict(r))

        documents_db: List[Dict[str, Any]] = [
            cls._doc_to_dict(doc)
            for doc in session.execute(
                select(ApplicationDocument).where(ApplicationDocument.deleted_at.is_(None))
            ).scalars().all()
        ]

        activities_db: List[Dict[str, Any]] = []
        for act in session.execute(
            select(ApplicationActivity).order_by(ApplicationActivity.created_at.desc())
        ).scalars().all():
            meta = dict(act.metadata_json or {})
            meta.setdefault("id", act.id)
            meta.setdefault("applicationId", act.application_id)
            meta.setdefault("type", act.activity_type)
            meta.setdefault("timestamp", cls._dt_to_iso(act.created_at))
            if "title" not in meta:
                meta["title"] = act.summary
            if "description" not in meta:
                meta["description"] = act.summary
            activities_db.append(meta)

        application_revisions_db: Dict[str, List[Dict[str, Any]]] = {}
        for rev in session.execute(
            select(ApplicationRevision).order_by(ApplicationRevision.version.desc())
        ).scalars().all():
            snap = dict(rev.snapshot_json or {})
            snap.setdefault("id", rev.id)
            snap.setdefault("applicationId", rev.application_id)
            snap.setdefault("version", rev.version)
            application_revisions_db.setdefault(rev.application_id, []).append(snap)

        ai_research_history_db: Dict[str, List[Dict[str, Any]]] = {}
        for res in session.execute(
            select(ApplicationAiResearchHistory).order_by(ApplicationAiResearchHistory.created_at.desc())
        ).scalars().all():
            rec = dict(res.result_json or {})
            rec.setdefault("id", res.id)
            rec.setdefault("applicationId", res.application_id)
            ai_research_history_db.setdefault(res.application_id, []).append(rec)

        reviewer_assignments_db: List[Dict[str, Any]] = []
        for asg in session.execute(
            select(ReviewerAssignment).order_by(ReviewerAssignment.assigned_at.desc())
        ).scalars().all():
            item: Dict[str, Any] = {
                "id": asg.id,
                "reviewerId": asg.reviewer_id,
                "applicationId": asg.application_id,
                "assignedBy": asg.assigned_by,
                "assignedAt": cls._dt_to_iso(asg.assigned_at),
                "status": asg.status,
            }
            if asg.reassigned_from is not None:
                item["reassignedFrom"] = asg.reassigned_from
            if asg.ended_at is not None:
                item["endedAt"] = cls._dt_to_iso(asg.ended_at)
            if asg.note is not None:
                item["note"] = asg.note
            reviewer_assignments_db.append(item)

        audit_logs_db: List[Dict[str, Any]] = []
        recent_audits = session.execute(
            select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(500)
        ).scalars().all()
        for ae in reversed(recent_audits):
            try:
                meta = json.loads(ae.metadata_json or "{}")
            except Exception:
                meta = {}
            audit_logs_db.append({
                "id": ae.id,
                "timestamp": ae.timestamp,
                "actorId": ae.actor_id,
                "actorRole": ae.actor_role,
                "category": meta.get("_category", "audit"),
                "action": ae.action,
                "targetType": ae.target_type,
                "targetId": ae.target_id,
                "result": ae.outcome,
                "details": meta,
            })

        with cls._runtime_sync_lock:
            cls._synced_runtime_ids["users"] = set(users_db.keys())
            cls._synced_runtime_ids["applications"] = {a["id"] for a in applications_db if a.get("id")}
            cls._synced_runtime_ids["requirements"] = {
                r["id"] for rlist in requirements_db.values() for r in rlist if isinstance(r, dict) and r.get("id")
            }
            cls._synced_runtime_ids["documents"] = {d["id"] for d in documents_db if d.get("id")}
            cls._synced_runtime_ids["activities"] = {act["id"] for act in activities_db if act.get("id")}
            cls._synced_runtime_ids["sessions"] = set(sessions_db.keys())
            cls._synced_runtime_ids["revisions"] = {
                rv["id"] for rlist in application_revisions_db.values() for rv in rlist if isinstance(rv, dict) and rv.get("id")
            }
            cls._synced_runtime_ids["ai_research"] = {
                rh["id"] for rlist in ai_research_history_db.values() for rh in rlist if isinstance(rh, dict) and rh.get("id")
            }
            cls._synced_runtime_ids["assignments"] = {a["id"] for a in reviewer_assignments_db if a.get("id")}
            cls._synced_runtime_ids["schemes"] = {s["id"] for s in merged_schemes if s.get("id")}

        return (
            users_db,
            applications_db,
            requirements_db,
            documents_db,
            activities_db,
            sessions_db,
            application_revisions_db,
            ai_research_history_db,
            audit_logs_db,
            reviewer_assignments_db,
            merged_schemes,
        )

    @classmethod
    def _upsert_user_graph(cls, session: Session, uid: str, u: Dict[str, Any]) -> None:
        org_id = f"org-{uid}"
        org = session.get(Organisation, org_id)
        org_name = str(u.get("organisation") or u.get("fullName") or f"Organisation {uid}").strip()[:255]
        if org is None:
            session.add(
                Organisation(
                    id=org_id,
                    name=org_name,
                    country=str(u.get("applicantCountry") or "India")[:100],
                    status="active",
                )
            )
            session.flush()
        else:
            org.name = org_name

        norm_role = cls._normalize_pg_role(u)
        known_cols = {
            "id", "fullName", "email", "passwordHash", "phone", "userType", "role",
            "organisation", "emailVerified", "whatsappVerified", "accountStatus",
            "suspendedAt", "suspendedBy", "suspensionReason", "roleChangedBy",
            "roleChangedAt", "preferences",
        }
        extra = {k: v for k, v in u.items() if k not in known_cols}
        pg_user = session.get(User, uid)
        if pg_user is None:
            pg_user = User(
                id=uid,
                full_name=str(u.get("fullName") or "User")[:200],
                email=str(u.get("email") or f"{uid}@local.invalid").strip().lower()[:255],
                password_hash=str(u.get("passwordHash") or ""),
                phone=str(u["phone"])[:40] if u.get("phone") else None,
                user_type=str(u.get("userType") or "Manufacturer")[:64],
                role=norm_role,
                organisation=str(u["organisation"])[:255] if u.get("organisation") else None,
                email_verified=bool(u.get("emailVerified", True)),
                whatsapp_verified=bool(u.get("whatsappVerified", False)),
                account_status=str(u.get("accountStatus") or "active")[:32],
                suspended_at=cls._parse_dt_or_now(u["suspendedAt"]) if u.get("suspendedAt") else None,
                suspended_by=u.get("suspendedBy"),
                suspension_reason=u.get("suspensionReason"),
                role_changed_by=u.get("roleChangedBy"),
                role_changed_at=cls._parse_dt_or_now(u["roleChangedAt"]) if u.get("roleChangedAt") else None,
                preferences_json=dict(u.get("preferences") or {}),
                extra_json=extra,
                created_at=cls._parse_dt_or_now(u.get("createdAt")),
            )
            session.add(pg_user)
        else:
            pg_user.full_name = str(u.get("fullName") or pg_user.full_name)[:200]
            if u.get("email"):
                pg_user.email = str(u["email"]).strip().lower()[:255]
            if u.get("passwordHash") is not None:
                pg_user.password_hash = str(u["passwordHash"])
            pg_user.phone = str(u["phone"])[:40] if u.get("phone") else None
            pg_user.user_type = str(u.get("userType") or pg_user.user_type)[:64]
            pg_user.role = norm_role
            pg_user.organisation = str(u["organisation"])[:255] if u.get("organisation") else None
            pg_user.email_verified = bool(u.get("emailVerified", pg_user.email_verified))
            pg_user.whatsapp_verified = bool(u.get("whatsappVerified", pg_user.whatsapp_verified))
            pg_user.account_status = str(u.get("accountStatus") or pg_user.account_status)[:32]
            pg_user.suspended_at = cls._parse_dt_or_now(u["suspendedAt"]) if u.get("suspendedAt") else None
            pg_user.suspended_by = u.get("suspendedBy")
            pg_user.suspension_reason = u.get("suspensionReason")
            pg_user.role_changed_by = u.get("roleChangedBy")
            pg_user.role_changed_at = cls._parse_dt_or_now(u["roleChangedAt"]) if u.get("roleChangedAt") else None
            pg_user.preferences_json = dict(u.get("preferences") or {})
            pg_user.extra_json = extra
        session.flush()

        mem_id = f"mem-{uid}"
        if not session.get(OrganisationMembership, mem_id):
            existing_mem = session.execute(
                select(OrganisationMembership).where(
                    OrganisationMembership.organisation_id == org_id,
                    OrganisationMembership.user_id == uid,
                )
            ).scalar_one_or_none()
            if not existing_mem:
                session.add(
                    OrganisationMembership(
                        id=mem_id,
                        organisation_id=org_id,
                        user_id=uid,
                        member_role="OWNER",
                        status="active",
                    )
                )

        prof_id = f"prof-{uid}"
        com_mfg = str(u.get("countryOfManufacture") or "India")[:100]
        prof = session.get(ManufacturerProfile, prof_id)
        if prof is None:
            session.add(
                ManufacturerProfile(
                    id=prof_id,
                    organisation_id=org_id,
                    user_id=uid,
                    legal_entity=str(u["organisation"])[:255] if u.get("organisation") else None,
                    applicant_country=str(u.get("applicantCountry") or "India")[:100],
                    country_of_manufacture=com_mfg,
                    is_foreign_manufacturer=(com_mfg.strip().lower() != "india"),
                    factory_location=str(u["factoryLocation"])[:255] if u.get("factoryLocation") else None,
                    company_review_required=bool(u.get("companyReviewRequired", False)),
                )
            )
        else:
            prof.legal_entity = str(u["organisation"])[:255] if u.get("organisation") else None
            prof.applicant_country = str(u.get("applicantCountry") or prof.applicant_country)[:100]
            prof.country_of_manufacture = com_mfg
            prof.is_foreign_manufacturer = (com_mfg.strip().lower() != "india")
            prof.factory_location = str(u["factoryLocation"])[:255] if u.get("factoryLocation") else None
            prof.company_review_required = bool(u.get("companyReviewRequired", False))

    @classmethod
    def _upsert_scheme(cls, session: Session, sc: Dict[str, Any]) -> None:
        sid = sc.get("id")
        if not sid:
            return
        row = session.get(RegulatoryScheme, sid)
        if row is None:
            session.add(
                RegulatoryScheme(
                    id=sid,
                    scheme_type=str(sc.get("schemeType") or "PRODUCT_CERTIFICATION_SCHEME")[:64],
                    official_scheme_name=str(sc.get("officialSchemeName") or sc.get("name") or sid)[:255],
                    name=str(sc.get("name") or sid)[:200],
                    code=str(sc.get("code") or sid)[:64],
                    active=bool(sc.get("active", True)),
                    verification_status=str(sc.get("verificationStatus") or "PENDING_VERIFICATION")[:64],
                    air_conditional=sc.get("airConditional"),
                    metadata_json=dict(sc),
                    version=int(sc.get("version") or 1),
                    updated_by=sc.get("updatedBy"),
                )
            )
        else:
            row.scheme_type = str(sc.get("schemeType") or row.scheme_type)[:64]
            row.official_scheme_name = str(sc.get("officialSchemeName") or sc.get("name") or row.official_scheme_name)[:255]
            row.name = str(sc.get("name") or row.name)[:200]
            row.code = str(sc.get("code") or row.code)[:64]
            row.active = bool(sc.get("active", True))
            row.verification_status = str(sc.get("verificationStatus") or row.verification_status)[:64]
            row.air_conditional = sc.get("airConditional")
            row.metadata_json = dict(sc)
            row.version = int(sc.get("version") or row.version)
            row.updated_by = sc.get("updatedBy")

    @classmethod
    def _upsert_application(
        cls,
        session: Session,
        a: Dict[str, Any],
        *,
        users_db: Dict[str, Dict[str, Any]],
    ) -> Optional[str]:
        aid = a.get("id")
        if not aid:
            return None
        uid = a.get("userId")
        org_id = a.get("organisationId") or (f"org-{uid}" if uid else None)
        if not org_id:
            return None
        if not session.get(Organisation, org_id):
            if uid and uid in users_db:
                cls._upsert_user_graph(session, uid, users_db[uid])
            elif session.get(User, uid) if uid else None:
                session.add(Organisation(id=org_id, name=f"Organisation {uid}", status="active"))
                session.flush()
            else:
                return None

        created_by = uid if (uid and session.get(User, uid) is not None) else None
        known_cols = {
            "id", "userId", "organisationId", "productName", "productCategory",
            "manufacturer", "modelNumber", "countryOfOrigin", "countryOfManufacture",
            "certificationScheme", "standardCode", "standardTitle", "status",
            "progress", "currentStage", "description", "regulatoryProfile", "version",
        }
        extra = {k: v for k, v in a.items() if k not in known_cols}
        row = session.get(Application, aid)
        if row is None:
            row = Application(
                id=aid,
                organisation_id=org_id,
                created_by_user_id=created_by,
                user_id=uid,
                product_name=str(a.get("productName") or "Product")[:255],
                product_category=str(a.get("productCategory") or "")[:150],
                manufacturer=str(a["manufacturer"])[:255] if a.get("manufacturer") else None,
                model_number=str(a["modelNumber"])[:150] if a.get("modelNumber") else None,
                country_of_origin=str(a["countryOfOrigin"])[:100] if a.get("countryOfOrigin") else None,
                country_of_manufacture=str(a["countryOfManufacture"])[:100] if a.get("countryOfManufacture") else None,
                certification_scheme=str(a.get("certificationScheme") or "Under Determination")[:150],
                standard_code=str(a.get("standardCode") or "Under Determination")[:150],
                standard_title=str(a.get("standardTitle") or "")[:300],
                status=str(a.get("status") or "Documents Pending")[:64],
                progress=int(a.get("progress") or 0),
                current_stage=str(a.get("currentStage") or "Requirement Checklist & Documentation")[:150],
                description=a.get("description"),
                regulatory_profile_json=dict(a.get("regulatoryProfile") or {}),
                extra_json=extra,
                version=int(a.get("version") or 1),
                created_at=cls._parse_dt_or_now(a.get("createdAt")),
            )
            session.add(row)
        else:
            row.product_name = str(a.get("productName") or row.product_name)[:255]
            row.product_category = str(a.get("productCategory") or "")[:150]
            row.manufacturer = str(a["manufacturer"])[:255] if a.get("manufacturer") else None
            row.model_number = str(a["modelNumber"])[:150] if a.get("modelNumber") else None
            row.country_of_origin = str(a["countryOfOrigin"])[:100] if a.get("countryOfOrigin") else None
            row.country_of_manufacture = str(a["countryOfManufacture"])[:100] if a.get("countryOfManufacture") else None
            row.certification_scheme = str(a.get("certificationScheme") or "Under Determination")[:150]
            row.standard_code = str(a.get("standardCode") or "Under Determination")[:150]
            row.standard_title = str(a.get("standardTitle") or "")[:300]
            row.status = str(a.get("status") or "Documents Pending")[:64]
            row.progress = int(a.get("progress") or 0)
            row.current_stage = str(a.get("currentStage") or "Requirement Checklist & Documentation")[:150]
            row.description = a.get("description")
            row.regulatory_profile_json = dict(a.get("regulatoryProfile") or {})
            row.extra_json = extra
            row.version = int(a.get("version") or row.version)
        session.flush()

        snap = a.get("regulatorySnapshot")
        if isinstance(snap, dict) and snap.get("snapshotId"):
            if not session.get(RegulatorySnapshot, snap["snapshotId"]):
                session.add(
                    RegulatorySnapshot(
                        snapshot_id=snap["snapshotId"],
                        organisation_id=org_id,
                        application_id=aid,
                        standard_code=str(snap.get("standardCode") or "Under Determination")[:150],
                        standard_title=str(snap.get("standardTitle") or "")[:300],
                        certification_scheme=str(snap.get("certificationScheme") or "Under Determination")[:150],
                        scheme_id=snap.get("schemeId"),
                        scheme_version=snap.get("schemeVersion"),
                        air_status=str(snap.get("airStatus") or "DETERMINE_BY_SCHEME")[:64],
                        previous_snapshot_id=snap.get("previousSnapshotId"),
                        source_versions_json=dict(snap.get("sourceVersions") or {}),
                        checklist_titles_json=list(snap.get("checklistTitles") or []),
                        reason=str(snap.get("reason") or "Initial application evaluation")[:300],
                    )
                )
        return org_id

    @classmethod
    def _upsert_requirement(cls, session: Session, aid: str, r: Dict[str, Any]) -> None:
        rid = r.get("id")
        if not rid:
            return
        app_obj = session.get(Application, aid)
        if not app_obj:
            return
        known_cols = {
            "id", "applicationId", "title", "description", "status",
            "documentStatus", "verificationStatus", "source", "sectionRef",
        }
        extra = {k: v for k, v in r.items() if k not in known_cols}
        row = session.get(ApplicationRequirement, rid)
        if row is None:
            session.add(
                ApplicationRequirement(
                    id=str(rid)[:96],
                    organisation_id=app_obj.organisation_id,
                    application_id=aid,
                    title=str(r.get("title") or "Requirement")[:300],
                    description=r.get("description"),
                    status=str(r.get("status") or "pending")[:64],
                    document_status=str(r.get("documentStatus") or "NOT UPLOADED")[:64],
                    verification_status=str(r.get("verificationStatus") or "NOT UPLOADED")[:64],
                    source=str(r["source"])[:300] if r.get("source") else None,
                    section_ref=str(r["sectionRef"])[:120] if r.get("sectionRef") else None,
                    extra_json=extra,
                )
            )
        else:
            row.title = str(r.get("title") or row.title)[:300]
            row.description = r.get("description")
            row.status = str(r.get("status") or "pending")[:64]
            row.document_status = str(r.get("documentStatus") or "NOT UPLOADED")[:64]
            row.verification_status = str(r.get("verificationStatus") or "NOT UPLOADED")[:64]
            row.source = str(r["source"])[:300] if r.get("source") else None
            row.section_ref = str(r["sectionRef"])[:120] if r.get("sectionRef") else None
            row.extra_json = extra

    @classmethod
    def _upsert_document(cls, session: Session, d: Dict[str, Any]) -> None:
        did = d.get("id")
        aid = d.get("applicationId")
        if not did or not aid:
            return
        app_obj = session.get(Application, aid)
        if not app_obj:
            return
        req_id = d.get("requirementId")
        if req_id:
            req_exists = session.execute(
                select(ApplicationRequirement.id).where(
                    ApplicationRequirement.application_id == aid,
                    ApplicationRequirement.id == req_id,
                )
            ).scalar_one_or_none()
            if not req_exists:
                req_id = None
        known_cols = {
            "id", "applicationId", "requirementId", "userId", "name", "fileName",
            "storagePath", "sha256", "fileSizeBytes", "status", "needsReReview",
            "verifiedBy", "verifiedAt", "reviewerNotes", "uploadedAt",
        }
        extra = {k: v for k, v in d.items() if k not in known_cols}
        row = session.get(ApplicationDocument, did)
        if row is None:
            session.add(
                ApplicationDocument(
                    id=did,
                    organisation_id=app_obj.organisation_id,
                    application_id=aid,
                    requirement_id=req_id,
                    user_id=d.get("userId"),
                    name=str(d.get("name") or "")[:300],
                    file_name=str(d.get("fileName") or "")[:300],
                    storage_path=str(d["storagePath"])[:500] if d.get("storagePath") else None,
                    sha256=str(d["sha256"])[:128] if d.get("sha256") else None,
                    file_size_bytes=int(d.get("fileSizeBytes") or 0),
                    status=str(d.get("status") or "Uploaded")[:64],
                    needs_re_review=bool(d.get("needsReReview", False)),
                    verified_by=d.get("verifiedBy"),
                    verified_at=d.get("verifiedAt"),
                    reviewer_notes=d.get("reviewerNotes"),
                    uploaded_at=d.get("uploadedAt"),
                    extra_json=extra,
                )
            )
        else:
            row.requirement_id = req_id
            row.user_id = d.get("userId")
            row.name = str(d.get("name") or "")[:300]
            row.file_name = str(d.get("fileName") or "")[:300]
            row.storage_path = str(d["storagePath"])[:500] if d.get("storagePath") else None
            row.sha256 = str(d["sha256"])[:128] if d.get("sha256") else None
            row.file_size_bytes = int(d.get("fileSizeBytes") or 0)
            row.status = str(d.get("status") or "Uploaded")[:64]
            row.needs_re_review = bool(d.get("needsReReview", False))
            row.verified_by = d.get("verifiedBy")
            row.verified_at = d.get("verifiedAt")
            row.reviewer_notes = d.get("reviewerNotes")
            row.uploaded_at = d.get("uploadedAt")
            row.deleted_at = None
            row.extra_json = extra

    @classmethod
    def _upsert_activity(cls, session: Session, act: Dict[str, Any]) -> None:
        act_id = act.get("id")
        aid = act.get("applicationId")
        if not act_id or not aid:
            return
        app_obj = session.get(Application, aid)
        if not app_obj:
            return
        if session.get(ApplicationActivity, act_id):
            return
        summary_txt = act.get("title") or act.get("description") or act.get("type") or "activity"
        if act.get("title") and act.get("description"):
            summary_txt = f"{act['title']}: {act['description']}"
        session.add(
            ApplicationActivity(
                id=str(act_id)[:64],
                organisation_id=app_obj.organisation_id,
                application_id=aid,
                actor_id=act.get("userId"),
                activity_type=str(act.get("type") or "general")[:64],
                summary=str(summary_txt)[:512],
                metadata_json=dict(act),
                created_at=cls._parse_dt_or_now(act.get("timestamp")),
            )
        )

    @classmethod
    def sync_runtime_state_tx(
        cls,
        session: Session,
        *,
        users_db: Dict[str, Dict[str, Any]],
        applications_db: List[Dict[str, Any]],
        requirements_db: Dict[str, List[Dict[str, Any]]],
        documents_db: List[Dict[str, Any]],
        activities_db: List[Dict[str, Any]],
        sessions_db: Dict[str, str],
        application_revisions_db: Dict[str, List[Dict[str, Any]]],
        ai_research_history_db: Dict[str, List[Dict[str, Any]]],
        reviewer_assignments_db: List[Dict[str, Any]],
        regulatory_schemes_db: List[Dict[str, Any]],
    ) -> None:
        """Persist in-memory runtime state mutations transactionally to PostgreSQL."""
        with cls._runtime_sync_lock:
            # 1. Upsert users, orgs, memberships, profiles
            for uid, u in list(users_db.items()):
                if isinstance(u, dict):
                    cls._upsert_user_graph(session, uid, u)
            session.flush()

            # 2. Upsert active sessions & revoke/delete removed sessions
            for jti, uid in list(sessions_db.items()):
                if not session.get(User, uid):
                    continue
                s_row = session.get(UserSession, jti)
                if s_row is None:
                    session.add(UserSession(jti=jti, user_id=uid, revoked=False))
                else:
                    s_row.user_id = uid
                    s_row.revoked = False
            removed_sessions = cls._synced_runtime_ids["sessions"] - set(sessions_db.keys())
            if removed_sessions:
                session.execute(
                    update(UserSession)
                    .where(UserSession.jti.in_(list(removed_sessions)))
                    .values(revoked=True)
                )
            session.flush()

            # 3. Upsert regulatory schemes
            for sc in list(regulatory_schemes_db):
                if isinstance(sc, dict):
                    cls._upsert_scheme(session, sc)
            session.flush()

            # 4. Upsert applications
            cur_app_ids: Set[str] = set()
            for a in list(applications_db):
                if isinstance(a, dict) and a.get("id"):
                    cls._upsert_application(session, a, users_db=users_db)
                    cur_app_ids.add(a["id"])
            session.flush()

            # 5. Upsert requirements
            cur_req_ids: Set[str] = set()
            for aid, rlist in list(requirements_db.items()):
                if not isinstance(rlist, list):
                    continue
                for r in rlist:
                    if isinstance(r, dict) and r.get("id"):
                        cls._upsert_requirement(session, aid, r)
                        cur_req_ids.add(r["id"])
            session.flush()

            # 6. Upsert documents
            cur_doc_ids: Set[str] = set()
            for d in list(documents_db):
                if isinstance(d, dict) and d.get("id"):
                    cls._upsert_document(session, d)
                    cur_doc_ids.add(d["id"])
            session.flush()

            # 7. Upsert activities
            cur_act_ids: Set[str] = set()
            for act in list(activities_db):
                if isinstance(act, dict) and act.get("id"):
                    cls._upsert_activity(session, act)
                    cur_act_ids.add(act["id"])

            # 8. Upsert revisions
            cur_rev_ids: Set[str] = set()
            for aid, rev_list in list(application_revisions_db.items()):
                app_obj = session.get(Application, aid)
                if not app_obj or not isinstance(rev_list, list):
                    continue
                for rv in rev_list:
                    rid = rv.get("id") if isinstance(rv, dict) else None
                    if not rid:
                        continue
                    cur_rev_ids.add(rid)
                    if session.get(ApplicationRevision, rid):
                        continue
                    ver = int(rv.get("version") or 1)
                    dup = session.execute(
                        select(ApplicationRevision).where(
                            ApplicationRevision.application_id == aid,
                            ApplicationRevision.version == ver,
                        )
                    ).scalar_one_or_none()
                    if dup:
                        continue
                    session.add(
                        ApplicationRevision(
                            id=str(rid)[:64],
                            organisation_id=app_obj.organisation_id,
                            application_id=aid,
                            version=ver,
                            changed_by=rv.get("editorId"),
                            change_reason=str(rv["changeReason"])[:400] if rv.get("changeReason") else None,
                            snapshot_json=dict(rv),
                            created_at=cls._parse_dt_or_now(rv.get("timestamp")),
                        )
                    )

            # 9. Upsert AI research history
            cur_ai_ids: Set[str] = set()
            for aid, hist_list in list(ai_research_history_db.items()):
                app_obj = session.get(Application, aid)
                if not app_obj or not isinstance(hist_list, list):
                    continue
                for rh in hist_list:
                    rh_id = rh.get("id") if isinstance(rh, dict) else None
                    if not rh_id:
                        continue
                    cur_ai_ids.add(rh_id)
                    row = session.get(ApplicationAiResearchHistory, rh_id)
                    if row is None:
                        session.add(
                            ApplicationAiResearchHistory(
                                id=str(rh_id)[:64],
                                organisation_id=app_obj.organisation_id,
                                application_id=aid,
                                actor_id=rh.get("generatedBy"),
                                query=str(rh.get("productName") or rh.get("standardCode") or ""),
                                result_json=dict(rh),
                                created_at=cls._parse_dt_or_now(rh.get("generatedAt")),
                            )
                        )
                    else:
                        row.result_json = dict(rh)

            # 10. Upsert reviewer assignments
            cur_asg_ids: Set[str] = set()
            for asg in list(reviewer_assignments_db):
                asg_id = asg.get("id") if isinstance(asg, dict) else None
                if not asg_id:
                    continue
                rev_id = asg.get("reviewerId")
                aid = asg.get("applicationId")
                if not rev_id or not aid or not session.get(User, rev_id) or not session.get(Application, aid):
                    continue
                cur_asg_ids.add(asg_id)
                row = session.get(ReviewerAssignment, asg_id)
                if row is None:
                    session.add(
                        ReviewerAssignment(
                            id=str(asg_id)[:64],
                            reviewer_id=rev_id,
                            application_id=aid,
                            assigned_by=asg.get("assignedBy"),
                            status=str(asg.get("status") or "active")[:32],
                            reassigned_from=asg.get("reassignedFrom"),
                            note=str(asg["note"])[:400] if asg.get("note") else None,
                            assigned_at=cls._parse_dt_or_now(asg.get("assignedAt")),
                            ended_at=cls._parse_dt_or_now(asg["endedAt"]) if asg.get("endedAt") else None,
                        )
                    )
                else:
                    row.status = str(asg.get("status") or row.status)[:32]
                    row.note = str(asg["note"])[:400] if asg.get("note") else None
                    row.ended_at = cls._parse_dt_or_now(asg["endedAt"]) if asg.get("endedAt") else None
            session.flush()

            # 11. Handle deletions of previously synced items (child-before-parent order)
            removed_asgs = cls._synced_runtime_ids["assignments"] - cur_asg_ids
            if removed_asgs:
                session.execute(delete(ReviewerAssignment).where(ReviewerAssignment.id.in_(list(removed_asgs))))

            removed_ai = cls._synced_runtime_ids["ai_research"] - cur_ai_ids
            if removed_ai:
                session.execute(delete(ApplicationAiResearchHistory).where(ApplicationAiResearchHistory.id.in_(list(removed_ai))))

            removed_revs = cls._synced_runtime_ids["revisions"] - cur_rev_ids
            if removed_revs:
                session.execute(delete(ApplicationRevision).where(ApplicationRevision.id.in_(list(removed_revs))))

            removed_acts = cls._synced_runtime_ids["activities"] - cur_act_ids
            if removed_acts:
                session.execute(delete(ApplicationActivity).where(ApplicationActivity.id.in_(list(removed_acts))))

            removed_docs = cls._synced_runtime_ids["documents"] - cur_doc_ids
            if removed_docs:
                held_docs = set(
                    session.execute(
                        select(LegalHold.document_id).where(LegalHold.document_id.in_(list(removed_docs)))
                    ).scalars().all()
                )
                deletable_docs = list(removed_docs - held_docs)
                if deletable_docs:
                    session.execute(delete(DocumentVersion).where(DocumentVersion.document_id.in_(deletable_docs)))
                    session.execute(delete(DocumentAnalysisResult).where(DocumentAnalysisResult.document_id.in_(deletable_docs)))
                    session.execute(delete(DocumentValidationHistory).where(DocumentValidationHistory.document_id.in_(deletable_docs)))
                    session.execute(delete(ApplicationDocument).where(ApplicationDocument.id.in_(deletable_docs)))
                if held_docs:
                    session.execute(
                        update(ApplicationDocument)
                        .where(ApplicationDocument.id.in_(list(held_docs)))
                        .values(deleted_at=_utcnow())
                    )

            removed_reqs = cls._synced_runtime_ids["requirements"] - cur_req_ids
            if removed_reqs:
                session.execute(delete(ApplicationRequirement).where(ApplicationRequirement.id.in_(list(removed_reqs))))

            removed_apps = cls._synced_runtime_ids["applications"] - cur_app_ids
            if removed_apps:
                held_apps = set(
                    session.execute(
                        select(LegalHold.application_id).where(LegalHold.application_id.in_(list(removed_apps)))
                    ).scalars().all()
                )
                deletable_apps = list(removed_apps - held_apps)
                if deletable_apps:
                    app_doc_ids = list(
                        session.execute(
                            select(ApplicationDocument.id).where(ApplicationDocument.application_id.in_(deletable_apps))
                        ).scalars().all()
                    )
                    if app_doc_ids:
                        session.execute(delete(DocumentVersion).where(DocumentVersion.document_id.in_(app_doc_ids)))
                        session.execute(delete(DocumentAnalysisResult).where(DocumentAnalysisResult.document_id.in_(app_doc_ids)))
                        session.execute(delete(DocumentValidationHistory).where(DocumentValidationHistory.document_id.in_(app_doc_ids)))
                    session.execute(delete(ReviewerAssignment).where(ReviewerAssignment.application_id.in_(deletable_apps)))
                    session.execute(delete(RegulatoryEvaluationHistory).where(RegulatoryEvaluationHistory.application_id.in_(deletable_apps)))
                    session.execute(delete(RegulatorySnapshot).where(RegulatorySnapshot.application_id.in_(deletable_apps)))
                    session.execute(delete(ApplicationActivity).where(ApplicationActivity.application_id.in_(deletable_apps)))
                    session.execute(delete(ApplicationRevision).where(ApplicationRevision.application_id.in_(deletable_apps)))
                    session.execute(delete(ApplicationAiResearchHistory).where(ApplicationAiResearchHistory.application_id.in_(deletable_apps)))
                    session.execute(delete(ApplicationDocument).where(ApplicationDocument.application_id.in_(deletable_apps)))
                    session.execute(delete(ApplicationRequirement).where(ApplicationRequirement.application_id.in_(deletable_apps)))
                    session.execute(delete(Application).where(Application.id.in_(deletable_apps)))

            removed_users = cls._synced_runtime_ids["users"] - set(users_db.keys())
            if removed_users:
                session.execute(
                    update(UserSession)
                    .where(UserSession.user_id.in_(list(removed_users)))
                    .values(revoked=True)
                )
                session.execute(
                    update(User)
                    .where(User.id.in_(list(removed_users)))
                    .values(account_status="deleted")
                )

            session.flush()

            cls._synced_runtime_ids["users"] = set(users_db.keys())
            cls._synced_runtime_ids["applications"] = cur_app_ids
            cls._synced_runtime_ids["requirements"] = cur_req_ids
            cls._synced_runtime_ids["documents"] = cur_doc_ids
            cls._synced_runtime_ids["activities"] = cur_act_ids
            cls._synced_runtime_ids["sessions"] = set(sessions_db.keys())
            cls._synced_runtime_ids["revisions"] = cur_rev_ids
            cls._synced_runtime_ids["ai_research"] = cur_ai_ids
            cls._synced_runtime_ids["assignments"] = cur_asg_ids
            cls._synced_runtime_ids["schemes"] = {s["id"] for s in regulatory_schemes_db if isinstance(s, dict) and s.get("id")}

    @staticmethod
    def _user_notif_to_dict(row: UserNotification) -> Dict[str, Any]:
        return {
            "id": row.id,
            "recipientUserId": row.recipient_user_id,
            "eventType": row.event_type,
            "title": row.title,
            "message": row.message,
            "linkUrl": row.link_url,
            "applicationId": row.application_id,
            "documentId": row.document_id,
            "isRead": bool(row.is_read),
            "readAt": row.read_at.isoformat() if row.read_at else None,
            "createdAt": row.created_at.isoformat() if row.created_at else _utcnow().isoformat(),
        }

    @staticmethod
    def create_user_notification_tx(
        session: Session,
        *,
        recipient_user_id: str,
        event_type: str,
        title: str,
        message: str,
        link_url: str,
        idempotency_key: str,
        application_id: Optional[str] = None,
        document_id: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        """Idempotently persist an in-app user notification. Returns (dict, created)."""
        existing = session.execute(
            select(UserNotification).where(UserNotification.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing:
            return PostgresRepository._user_notif_to_dict(existing), False
        if not session.get(User, recipient_user_id):
            raise KeyError("Recipient user not found")
        row = UserNotification(
            id=f"un-{secrets.token_hex(6)}",
            recipient_user_id=recipient_user_id,
            event_type=event_type[:64],
            title=title[:255],
            message=message,
            link_url=link_url[:512],
            application_id=application_id,
            document_id=document_id,
            idempotency_key=idempotency_key[:128],
            is_read=False,
            created_at=_utcnow(),
        )
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
            return PostgresRepository._user_notif_to_dict(row), True
        except IntegrityError:
            dup = session.execute(
                select(UserNotification).where(UserNotification.idempotency_key == idempotency_key)
            ).scalar_one()
            return PostgresRepository._user_notif_to_dict(dup), False

    @staticmethod
    def list_user_notifications_tx(
        session: Session,
        *,
        recipient_user_id: str,
        limit: int = 30,
    ) -> Dict[str, Any]:
        rows = session.execute(
            select(UserNotification)
            .where(UserNotification.recipient_user_id == recipient_user_id)
            .order_by(UserNotification.created_at.desc())
            .limit(max(1, min(limit, 100)))
        ).scalars().all()
        unread_count = session.execute(
            select(func.count())
            .select_from(UserNotification)
            .where(
                UserNotification.recipient_user_id == recipient_user_id,
                UserNotification.is_read.is_(False),
            )
        ).scalar_one()
        return {
            "notifications": [PostgresRepository._user_notif_to_dict(r) for r in rows],
            "unreadCount": int(unread_count or 0),
        }

    @staticmethod
    def mark_user_notification_read_tx(
        session: Session,
        *,
        recipient_user_id: str,
        notification_id: str,
    ) -> Optional[Dict[str, Any]]:
        row = session.get(UserNotification, notification_id)
        if not row:
            return None
        if row.recipient_user_id != recipient_user_id:
            raise PermissionError("Cannot modify another user's notification.")
        if not row.is_read:
            row.is_read = True
            row.read_at = _utcnow()
            session.flush()
        return PostgresRepository._user_notif_to_dict(row)

    @staticmethod
    def mark_all_user_notifications_read_tx(
        session: Session,
        *,
        recipient_user_id: str,
    ) -> int:
        now = _utcnow()
        res = session.execute(
            update(UserNotification)
            .where(
                UserNotification.recipient_user_id == recipient_user_id,
                UserNotification.is_read.is_(False),
            )
            .values(is_read=True, read_at=now)
        )
        session.flush()
        return int(res.rowcount or 0)

    # ------------------------------------------------------------------
    # Multi-channel notification deliveries & push subscriptions
    # ------------------------------------------------------------------
    @staticmethod
    def _delivery_to_dict(row: NotificationDelivery) -> Dict[str, Any]:
        return {
            "id": row.id,
            "notificationId": row.notification_id,
            "recipientUserId": row.recipient_user_id,
            "eventId": row.event_id,
            "eventType": row.event_type,
            "priority": row.priority,
            "channel": row.channel,
            "status": row.status,
            "idempotencyKey": row.idempotency_key,
            "attemptCount": int(row.attempt_count or 0),
            "maxAttempts": int(row.max_attempts or 3),
            "nextRetryAt": row.next_retry_at.isoformat() if row.next_retry_at else None,
            "lastAttemptAt": row.last_attempt_at.isoformat() if row.last_attempt_at else None,
            "providerRef": row.provider_ref,
            "providerResponseCategory": row.provider_response_category,
            "failureCategory": row.failure_category,
            "errorSummary": row.error_summary,
            "payload": dict(row.payload_json or {}),
            "createdAt": row.created_at.isoformat() if row.created_at else None,
            "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
        }

    @staticmethod
    def enqueue_delivery_tx(
        session: Session,
        *,
        notification_id: Optional[str],
        recipient_user_id: str,
        event_id: str,
        event_type: str,
        priority: str,
        channel: str,
        idempotency_key: str,
        payload_json: Dict[str, Any],
        status: str = "PENDING",
        max_attempts: int = 3,
        next_retry_at: Optional[datetime] = None,
        provider_response_category: Optional[str] = None,
        failure_category: Optional[str] = None,
        error_summary: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        """Idempotently enqueue a per-channel notification delivery row."""
        existing = session.execute(
            select(NotificationDelivery).where(NotificationDelivery.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing:
            return PostgresRepository._delivery_to_dict(existing), False
        now = _utcnow()
        row = NotificationDelivery(
            id=f"nd-{secrets.token_hex(8)}",
            notification_id=notification_id,
            recipient_user_id=recipient_user_id,
            event_id=event_id[:128],
            event_type=event_type[:64],
            priority=priority[:16],
            channel=channel[:32],
            status=status[:32],
            idempotency_key=idempotency_key[:160],
            attempt_count=0,
            max_attempts=max_attempts,
            next_retry_at=next_retry_at or now,
            provider_response_category=provider_response_category[:64] if provider_response_category else None,
            failure_category=failure_category[:64] if failure_category else None,
            error_summary=error_summary[:255] if error_summary else None,
            payload_json=dict(payload_json or {}),
            created_at=now,
            updated_at=now,
        )
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
            return PostgresRepository._delivery_to_dict(row), True
        except IntegrityError:
            dup = session.execute(
                select(NotificationDelivery).where(NotificationDelivery.idempotency_key == idempotency_key)
            ).scalar_one()
            return PostgresRepository._delivery_to_dict(dup), False

    @staticmethod
    def claim_due_deliveries_tx(
        session: Session,
        *,
        limit: int = 20,
        stale_processing_seconds: int = 120,
    ) -> List[Dict[str, Any]]:
        """Recover stale PROCESSING leases and claim due PENDING/RETRY_SCHEDULED deliveries."""
        now = _utcnow()
        stale_cutoff = now - timedelta(seconds=max(30, stale_processing_seconds))
        session.execute(
            update(NotificationDelivery)
            .where(
                NotificationDelivery.status == "PROCESSING",
                NotificationDelivery.updated_at <= stale_cutoff,
            )
            .values(status="RETRY_SCHEDULED", next_retry_at=now, updated_at=now)
        )
        rows = session.execute(
            select(NotificationDelivery)
            .where(
                NotificationDelivery.status.in_(["PENDING", "RETRY_SCHEDULED"]),
                or_(NotificationDelivery.next_retry_at.is_(None), NotificationDelivery.next_retry_at <= now),
            )
            .order_by(NotificationDelivery.created_at.asc())
            .limit(max(1, min(limit, 100)))
            .with_for_update(skip_locked=True)
        ).scalars().all()
        claimed: List[Dict[str, Any]] = []
        for r in rows:
            r.status = "PROCESSING"
            r.attempt_count = int(r.attempt_count or 0) + 1
            r.last_attempt_at = now
            r.updated_at = now
            claimed.append(PostgresRepository._delivery_to_dict(r))
        session.flush()
        return claimed

    @staticmethod
    def mark_delivery_result_tx(
        session: Session,
        *,
        delivery_id: str,
        status: str,
        provider_ref: Optional[str] = None,
        provider_response_category: Optional[str] = None,
        failure_category: Optional[str] = None,
        error_summary: Optional[str] = None,
        next_retry_at: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        row = session.get(NotificationDelivery, delivery_id)
        if not row:
            return None
        row.status = status[:32]
        if provider_ref is not None:
            row.provider_ref = provider_ref[:255]
        if provider_response_category is not None:
            row.provider_response_category = provider_response_category[:64]
        if failure_category is not None:
            row.failure_category = failure_category[:64]
        if error_summary is not None:
            row.error_summary = error_summary[:255]
        row.next_retry_at = next_retry_at
        row.updated_at = _utcnow()
        session.flush()
        return PostgresRepository._delivery_to_dict(row)

    @staticmethod
    def update_delivery_status_by_provider_ref_tx(
        session: Session,
        *,
        channel: str,
        provider_ref: str,
        status: str,
        provider_response_category: Optional[str] = None,
        failure_category: Optional[str] = None,
        error_summary: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if not provider_ref:
            return None
        row = session.execute(
            select(NotificationDelivery)
            .where(
                NotificationDelivery.channel == channel,
                NotificationDelivery.provider_ref == provider_ref,
            )
            .order_by(NotificationDelivery.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if not row:
            return None
        row.status = status[:32]
        if provider_response_category is not None:
            row.provider_response_category = provider_response_category[:64]
        if failure_category is not None:
            row.failure_category = failure_category[:64]
        if error_summary is not None:
            row.error_summary = error_summary[:255]
        row.updated_at = _utcnow()
        session.flush()
        return PostgresRepository._delivery_to_dict(row)

    @staticmethod
    def list_deliveries_admin_tx(
        session: Session,
        *,
        channel: Optional[str] = None,
        status: Optional[str] = None,
        recipient_user_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        stmt = select(NotificationDelivery)
        if channel:
            stmt = stmt.where(NotificationDelivery.channel == channel)
        if status:
            stmt = stmt.where(NotificationDelivery.status == status)
        if recipient_user_id:
            stmt = stmt.where(NotificationDelivery.recipient_user_id == recipient_user_id)
        rows = session.execute(
            stmt.order_by(NotificationDelivery.created_at.desc()).limit(max(1, min(limit, 200)))
        ).scalars().all()
        return [PostgresRepository._delivery_to_dict(r) for r in rows]

    @staticmethod
    def _push_sub_to_dict(row: PushSubscription) -> Dict[str, Any]:
        return {
            "id": row.id,
            "userId": row.user_id,
            "endpoint": row.endpoint,
            "endpointHash": row.endpoint_hash,
            "p256dh": row.p256dh,
            "auth": row.auth,
            "userAgent": row.user_agent,
            "active": bool(row.active),
            "createdAt": row.created_at.isoformat() if row.created_at else None,
            "lastSeenAt": row.last_seen_at.isoformat() if row.last_seen_at else None,
        }

    @staticmethod
    def upsert_push_subscription_tx(
        session: Session,
        *,
        user_id: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: Optional[str] = None,
    ) -> Dict[str, Any]:
        endpoint_hash = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
        now = _utcnow()
        existing = session.execute(
            select(PushSubscription).where(
                PushSubscription.user_id == user_id,
                PushSubscription.endpoint_hash == endpoint_hash,
            )
        ).scalar_one_or_none()
        if existing:
            existing.endpoint = endpoint
            existing.p256dh = p256dh
            existing.auth = auth
            existing.user_agent = user_agent[:255] if user_agent else existing.user_agent
            existing.active = True
            existing.last_seen_at = now
            session.flush()
            return PostgresRepository._push_sub_to_dict(existing)
        row = PushSubscription(
            id=f"ps-{secrets.token_hex(8)}",
            user_id=user_id,
            endpoint=endpoint,
            endpoint_hash=endpoint_hash,
            p256dh=p256dh,
            auth=auth,
            user_agent=user_agent[:255] if user_agent else None,
            active=True,
            created_at=now,
            last_seen_at=now,
        )
        session.add(row)
        session.flush()
        return PostgresRepository._push_sub_to_dict(row)

    @staticmethod
    def deactivate_push_subscription_tx(
        session: Session,
        *,
        user_id: str,
        endpoint: Optional[str] = None,
    ) -> int:
        stmt = update(PushSubscription).where(PushSubscription.user_id == user_id, PushSubscription.active.is_(True))
        if endpoint:
            endpoint_hash = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
            stmt = stmt.where(PushSubscription.endpoint_hash == endpoint_hash)
        res = session.execute(stmt.values(active=False, last_seen_at=_utcnow()))
        session.flush()
        return int(res.rowcount or 0)

    @staticmethod
    def list_active_push_subscriptions_tx(
        session: Session,
        *,
        user_id: str,
    ) -> List[Dict[str, Any]]:
        rows = session.execute(
            select(PushSubscription)
            .where(PushSubscription.user_id == user_id, PushSubscription.active.is_(True))
            .order_by(PushSubscription.last_seen_at.desc())
        ).scalars().all()
        return [PostgresRepository._push_sub_to_dict(r) for r in rows]
