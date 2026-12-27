"""
ISense Stage 2.11: Centralised Audit Trail & Security Event Logging Service.

Maintains two strictly separated append-only SQLite event streams inside the
existing audit_trail.sqlite3 database:
  1. `business_audit_events` (eventCategory = 'BUSINESS')
  2. `security_events`       (eventCategory = 'SECURITY')
Plus deduplicated `security_alerts` and configurable retention metadata.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from audit_store import (
    DEFAULT_AUDIT_RETENTION_DAYS,
    _csv_safe,
    sanitise_ip,
    sanitise_user_agent,
)
from db.database import get_database_url, get_db
from db.models import (
    AuditEvent,
    BusinessAuditEvent,
    LegalHold,
    LegalHoldHistory,
    SecurityAlert,
    SecurityAlertHistory,
    SecurityEvent,
    SecurityNotification,
)
from db.repository import PostgresRepository

BUSINESS_RETENTION_DAYS = int(os.getenv("BUSINESS_AUDIT_RETENTION_DAYS", "2555"))  # 7 years configurable
SECURITY_RETENTION_DAYS = int(os.getenv("SECURITY_AUDIT_RETENTION_DAYS", str(DEFAULT_AUDIT_RETENTION_DAYS)))
MIN_BUSINESS_RETENTION_DAYS = 365
MIN_SECURITY_RETENTION_DAYS = 90

VALID_CATEGORIES = {"BUSINESS", "SECURITY"}
VALID_OUTCOMES = {"SUCCESS", "FAILURE", "DENIED", "BLOCKED"}
VALID_SEVERITIES = {"INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"}
VALID_SOURCES = {"WEB", "API", "SYSTEM", "ADMIN"}

_REDACT_KEY_RX = re.compile(
    r"(password|passwd|pwd|secret|token|otp|jwt|csrf|api[_-]?key|smtp|auth(?:orization)?|"
    r"cookie|salt|hash|file[_-]?bytes|full[_-]?text|extracted[_-]?text|raw[_-]?content|"
    r"private[_-]?key|refresh[_-]?token|access[_-]?token|session[_-]?secret|ssn|aadhaar|pan)",
    re.IGNORECASE,
)


def redact_audit_payload(data: Any) -> Any:
    """Recursively redact secrets, credentials, OTPs, JWTs, and full document contents."""
    if data is None:
        return None
    if isinstance(data, dict):
        out: Dict[str, Any] = {}
        for k, v in data.items():
            ks = str(k)
            if _REDACT_KEY_RX.search(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_audit_payload(v)
        return out
    if isinstance(data, list):
        return [redact_audit_payload(item) for item in data[:25]]
    if isinstance(data, (bytes, bytearray)):
        return "[REDACTED_BYTES]"
    if isinstance(data, str):
        val = data
        val = re.sub(r"AIza[0-9A-Za-z_-]{16,}", "[REDACTED_API_KEY]", val)
        val = re.sub(r"sk-[0-9A-Za-z]{16,}", "[REDACTED_API_KEY]", val)
        val = re.sub(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "[REDACTED_JWT]", val)
        val = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer [REDACTED]", val, flags=re.IGNORECASE)
        val = re.sub(r"\$argon2[a-z0-9$,=+/.-]+", "[REDACTED_HASH]", val, flags=re.IGNORECASE)
        return val[:300]
    return data


def _json_dumps_redacted(obj: Any) -> str:
    if obj is None:
        return "null"
    return json.dumps(redact_audit_payload(obj), sort_keys=True, ensure_ascii=False)


class CentralAuditService:
    """Append-only, hash-chained Business Audit Trail & Security Event Log."""

    ALERT_THRESHOLDS = {
        "login_failed": {"count": 5, "window": 900, "severity": "HIGH", "title": "Repeated Failed Login Attempts"},
        "otp_failed": {"count": 5, "window": 900, "severity": "HIGH", "title": "Multiple OTP Verification Failures"},
        "access_denied": {"count": 5, "window": 900, "severity": "MEDIUM", "title": "Repeated Access Denied Events"},
        "cross_tenant_attempt": {"count": 1, "window": 300, "severity": "HIGH", "title": "Cross-Tenant Access Attempt"},
        "admin_role_changed": {"count": 1, "window": 60, "severity": "HIGH", "title": "Administrator Role Change"},
        "account_deleted": {"count": 1, "window": 300, "severity": "MEDIUM", "title": "Account Deletion Activity"},
        "audit_integrity_failure": {"count": 1, "window": 60, "severity": "CRITICAL", "title": "Audit Integrity Verification Failure"},
        "document_downloaded": {"count": 20, "window": 600, "severity": "MEDIUM", "title": "Unusual Document Download Volume"},
    }

    def __init__(self, db_path: Optional[str] = None):
        self._explicit_db_path = db_path
        if not db_path:
            base_dir = os.path.abspath(
                os.getenv("ISENSE_STORAGE_DIR", os.path.join(os.path.dirname(__file__), "storage"))
            )
            db_path = os.path.join(base_dir, "audit_trail.sqlite3")
        self.db_path = db_path
        self._lock = threading.RLock()
        if not self._use_postgres():
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
            self._init_schema()

    def _use_postgres(self) -> bool:
        return bool(get_database_url()) and (
            self._explicit_db_path is None
            or os.path.basename(os.path.abspath(self.db_path)) == "audit_trail.sqlite3"
        )

    def _connect(self) -> sqlite3.Connection:
        if self._use_postgres():
            raise RuntimeError("SQLite _connect() cannot be used when PostgreSQL is configured.")
        conn = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _table_for(self, category: str) -> str:
        return "security_events" if category == "SECURITY" else "business_audit_events"

    def _init_schema(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        col_ddl = """
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT UNIQUE NOT NULL,
            event_type TEXT NOT NULL,
            event_category TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            created_epoch REAL NOT NULL,
            actor_id TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            application_id TEXT,
            document_id TEXT,
            action TEXT NOT NULL,
            outcome TEXT NOT NULL,
            severity TEXT NOT NULL,
            source TEXT NOT NULL,
            correlation_id TEXT NOT NULL,
            ip_address TEXT NOT NULL DEFAULT 'unknown',
            user_agent TEXT NOT NULL DEFAULT '',
            change_summary TEXT NOT NULL DEFAULT '',
            before_state_json TEXT NOT NULL DEFAULT 'null',
            after_state_json TEXT NOT NULL DEFAULT 'null',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            retention_category TEXT NOT NULL,
            prev_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL
        """
        with self._lock, self._connect() as conn:
            conn.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS business_audit_events ({col_ddl});
                CREATE TABLE IF NOT EXISTS security_events ({col_ddl});
                CREATE TABLE IF NOT EXISTS security_alerts (
                    id TEXT PRIMARY KEY,
                    alert_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    correlation_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{{}}',
                    created_at TEXT NOT NULL,
                    created_epoch REAL NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    assigned_to TEXT,
                    resolution_note TEXT,
                    resolved_at TEXT,
                    history_json TEXT NOT NULL DEFAULT '[]',
                    version INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS security_notifications (
                    id TEXT PRIMARY KEY,
                    alert_id TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );
                CREATE TABLE IF NOT EXISTS legal_holds (
                    id TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    placed_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_biz_ts ON business_audit_events(created_epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_biz_actor ON business_audit_events(actor_id);
                CREATE INDEX IF NOT EXISTS idx_biz_app ON business_audit_events(application_id);
                CREATE INDEX IF NOT EXISTS idx_biz_doc ON business_audit_events(document_id);
                CREATE INDEX IF NOT EXISTS idx_sec_ts ON security_events(created_epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_sec_actor ON security_events(actor_id);
                CREATE INDEX IF NOT EXISTS idx_sec_type ON security_events(event_type);
                """
            )
            existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(security_alerts)").fetchall()}
            for col_name, col_def in [
                ("status", "TEXT NOT NULL DEFAULT 'OPEN'"),
                ("assigned_to", "TEXT"),
                ("resolution_note", "TEXT"),
                ("resolved_at", "TEXT"),
                ("history_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("version", "INTEGER NOT NULL DEFAULT 1"),
            ]:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE security_alerts ADD COLUMN {col_name} {col_def}")

    def record_event(
        self,
        *,
        event_type: str,
        event_category: str,
        actor_id: str,
        actor_role: str,
        target_type: str,
        target_id: str,
        action: str,
        outcome: str = "SUCCESS",
        severity: str = "INFO",
        source: str = "API",
        correlation_id: Optional[str] = None,
        application_id: Optional[str] = None,
        document_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        change_summary: str = "",
        before_state: Any = None,
        after_state: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
        retention_category: Optional[str] = None,
    ) -> Dict[str, Any]:
        cat = (event_category or "BUSINESS").strip().upper()
        if cat not in VALID_CATEGORIES:
            cat = "BUSINESS"
        out = (outcome or "SUCCESS").strip().upper()
        if out not in VALID_OUTCOMES:
            out = "SUCCESS"
        sev = (severity or "INFO").strip().upper()
        if sev not in VALID_SEVERITIES:
            sev = "INFO"
        src = (source or "API").strip().upper()
        if src not in VALID_SOURCES:
            src = "API"

        now_epoch = time.time()
        ts = datetime.now(timezone.utc).isoformat()
        evt_id = f"evt-{secrets.token_hex(8)}"
        corr_id = (correlation_id or f"corr-{secrets.token_hex(6)}")[:64]
        ip_clean = sanitise_ip(ip_address)
        ua_clean = sanitise_user_agent(user_agent)
        summary_clean = str(redact_audit_payload(change_summary or ""))[:300]
        before_json = _json_dumps_redacted(before_state)
        after_json = _json_dumps_redacted(after_state)
        meta_json = _json_dumps_redacted(metadata or {})
        ret_cat = retention_category or ("SECURITY_OPERATIONAL" if cat == "SECURITY" else "BUSINESS_REGULATORY")

        if self._use_postgres():
            return self._record_event_pg(
                event_type=event_type,
                cat=cat,
                actor_id=str(actor_id),
                actor_role=str(actor_role),
                target_type=str(target_type),
                target_id=str(target_id),
                action=str(action),
                out=out,
                sev=sev,
                src=src,
                corr_id=corr_id,
                application_id=application_id,
                document_id=document_id,
                ip_clean=ip_clean,
                ua_clean=ua_clean,
                summary_clean=summary_clean,
                before_state=redact_audit_payload(before_state),
                after_state=redact_audit_payload(after_state),
                metadata=redact_audit_payload(metadata or {}),
                ret_cat=ret_cat,
            )

        table = self._table_for(cat)

        with self._lock, self._connect() as conn:
            last = conn.execute(f"SELECT event_hash FROM {table} ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = last["event_hash"] if last else ("0" * 64)
            hash_input = "|".join([
                evt_id, event_type, cat, ts, str(actor_id), str(actor_role),
                str(target_type), str(target_id), str(application_id or ""),
                str(document_id or ""), str(action), out, sev, corr_id,
                summary_clean, before_json, after_json, meta_json, prev_hash,
            ])
            event_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()

            conn.execute(
                f"""
                INSERT INTO {table} (
                    event_id, event_type, event_category, timestamp, created_epoch,
                    actor_id, actor_role, target_type, target_id, application_id, document_id,
                    action, outcome, severity, source, correlation_id, ip_address, user_agent,
                    change_summary, before_state_json, after_state_json, metadata_json,
                    retention_category, prev_hash, event_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evt_id, event_type, cat, ts, now_epoch,
                    str(actor_id), str(actor_role), str(target_type), str(target_id),
                    application_id, document_id, str(action), out, sev, src, corr_id,
                    ip_clean, ua_clean, summary_clean, before_json, after_json, meta_json,
                    ret_cat, prev_hash, event_hash,
                ),
            )
            self._evaluate_alert_thresholds(conn, event_type, str(actor_id), corr_id, now_epoch, ts, table)

        return {
            "eventId": evt_id,
            "eventType": event_type,
            "eventCategory": cat,
            "timestamp": ts,
            "actorId": str(actor_id),
            "actorRole": str(actor_role),
            "targetType": str(target_type),
            "targetId": str(target_id),
            "applicationId": application_id,
            "documentId": document_id,
            "action": str(action),
            "outcome": out,
            "severity": sev,
            "source": src,
            "correlationId": corr_id,
            "ipAddress": ip_clean,
            "userAgent": ua_clean,
            "changeSummary": summary_clean,
            "beforeState": json.loads(before_json),
            "afterState": json.loads(after_json),
            "metadata": json.loads(meta_json),
            "retentionCategory": ret_cat,
            "prevHash": prev_hash,
            "eventHash": event_hash,
        }

    def _record_event_pg(
        self,
        *,
        event_type: str,
        cat: str,
        actor_id: str,
        actor_role: str,
        target_type: str,
        target_id: str,
        action: str,
        out: str,
        sev: str,
        src: str,
        corr_id: str,
        application_id: Optional[str],
        document_id: Optional[str],
        ip_clean: str,
        ua_clean: str,
        summary_clean: str,
        before_state: Any,
        after_state: Any,
        metadata: Dict[str, Any],
        ret_cat: str,
    ) -> Dict[str, Any]:
        model = SecurityEvent if cat == "SECURITY" else BusinessAuditEvent
        with get_db() as session:
            eid = PostgresRepository.record_audit_event_tx(
                session,
                event_category=cat,
                event_type=event_type,
                actor_id=actor_id,
                actor_role=actor_role,
                target_type=target_type,
                target_id=target_id,
                action=action,
                outcome=out,
                severity=sev,
                application_id=application_id,
                document_id=document_id,
                correlation_id=corr_id,
                change_summary=summary_clean,
                before_state=before_state,
                after_state=after_state,
                metadata=metadata,
            )
            row = session.execute(select(model).where(model.event_id == eid)).scalar_one()
            row.ip_address = ip_clean
            row.user_agent = ua_clean
            row.source = src
            row.retention_category = ret_cat
            session.flush()
            self._evaluate_alert_thresholds_pg(
                session,
                event_type=event_type,
                actor_id=actor_id,
                correlation_id=corr_id,
                now_epoch=float(row.created_epoch),
                ts=row.timestamp,
                model=model,
            )
            return self._pg_row_to_event(row)

    def _evaluate_alert_thresholds_pg(
        self,
        session: Session,
        *,
        event_type: str,
        actor_id: str,
        correlation_id: str,
        now_epoch: float,
        ts: str,
        model: Any,
    ) -> None:
        rule = self.ALERT_THRESHOLDS.get(event_type)
        if not rule:
            return
        since = now_epoch - rule["window"]
        cnt = int(
            session.execute(
                select(func.count())
                .select_from(model)
                .where(
                    model.event_type == event_type,
                    model.actor_id == actor_id,
                    model.created_epoch >= since,
                )
            ).scalar_one()
        )
        if cnt < rule["count"]:
            return
        existing = session.execute(
            select(SecurityAlert.id).where(
                SecurityAlert.alert_type == event_type,
                SecurityAlert.actor_id == actor_id,
                SecurityAlert.created_epoch >= since,
            ).limit(1)
        ).scalar_one_or_none()
        if existing:
            return
        session.add(
            SecurityAlert(
                id=f"alt-{secrets.token_hex(6)}",
                alert_type=event_type,
                title=rule["title"],
                severity=rule["severity"],
                actor_id=actor_id,
                correlation_id=correlation_id,
                details_json={"observedCount": cnt, "windowSeconds": rule["window"]},
                created_at=ts,
                created_epoch=now_epoch,
                acknowledged=False,
                status="OPEN",
                version=1,
            )
        )
        session.flush()

    @staticmethod
    def _pg_row_to_event(r: Any) -> Dict[str, Any]:
        return {
            "eventId": r.event_id,
            "eventType": r.event_type,
            "eventCategory": r.event_category,
            "timestamp": r.timestamp,
            "actorId": r.actor_id,
            "actorRole": r.actor_role,
            "targetType": r.target_type,
            "targetId": r.target_id,
            "applicationId": r.application_id,
            "documentId": r.document_id,
            "action": r.action,
            "outcome": r.outcome,
            "severity": r.severity,
            "source": r.source,
            "correlationId": r.correlation_id,
            "ipAddress": r.ip_address,
            "userAgent": r.user_agent,
            "changeSummary": r.change_summary,
            "beforeState": json.loads(r.before_state_json or "null"),
            "afterState": json.loads(r.after_state_json or "null"),
            "metadata": json.loads(r.metadata_json or "{}"),
            "retentionCategory": r.retention_category,
            "prevHash": r.prev_hash,
            "eventHash": r.event_hash,
        }

    def _evaluate_alert_thresholds(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        actor_id: str,
        correlation_id: str,
        now_epoch: float,
        ts: str,
        table: str,
    ) -> None:
        rule = self.ALERT_THRESHOLDS.get(event_type)
        if not rule:
            return
        since = now_epoch - rule["window"]
        cnt = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE event_type = ? AND actor_id = ? AND created_epoch >= ?",
            (event_type, actor_id, since),
        ).fetchone()[0]
        if int(cnt) < rule["count"]:
            return
        # Deduplicate alerts within the same window for the same (alert_type, actor_id)
        existing = conn.execute(
            "SELECT id FROM security_alerts WHERE alert_type = ? AND actor_id = ? AND created_epoch >= ?",
            (event_type, actor_id, since),
        ).fetchone()
        if existing:
            return
        conn.execute(
            """
            INSERT INTO security_alerts (id, alert_type, title, severity, actor_id, correlation_id, details_json, created_at, created_epoch)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"alt-{secrets.token_hex(6)}",
                event_type,
                rule["title"],
                rule["severity"],
                actor_id,
                correlation_id,
                json.dumps({"observedCount": int(cnt), "windowSeconds": rule["window"]}),
                ts,
                now_epoch,
            ),
        )

    @staticmethod
    def _row_to_event(r: sqlite3.Row) -> Dict[str, Any]:
        return {
            "eventId": r["event_id"],
            "eventType": r["event_type"],
            "eventCategory": r["event_category"],
            "timestamp": r["timestamp"],
            "actorId": r["actor_id"],
            "actorRole": r["actor_role"],
            "targetType": r["target_type"],
            "targetId": r["target_id"],
            "applicationId": r["application_id"],
            "documentId": r["document_id"],
            "action": r["action"],
            "outcome": r["outcome"],
            "severity": r["severity"],
            "source": r["source"],
            "correlationId": r["correlation_id"],
            "ipAddress": r["ip_address"],
            "userAgent": r["user_agent"],
            "changeSummary": r["change_summary"],
            "beforeState": json.loads(r["before_state_json"]),
            "afterState": json.loads(r["after_state_json"]),
            "metadata": json.loads(r["metadata_json"]),
            "retentionCategory": r["retention_category"],
            "prevHash": r["prev_hash"],
            "eventHash": r["event_hash"],
        }

    def query_events(
        self,
        *,
        event_category: str = "BUSINESS",
        page: int = 1,
        page_size: int = 25,
        actor_id: Optional[str] = None,
        event_type: Optional[str] = None,
        severity: Optional[str] = None,
        outcome: Optional[str] = None,
        application_id: Optional[str] = None,
        document_id: Optional[str] = None,
        event_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        allowed_target_types: Optional[List[str]] = None,
        allowed_application_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        cat = "SECURITY" if (event_category or "").upper() == "SECURITY" else "BUSINESS"
        if self._use_postgres():
            return self._query_events_pg(
                cat=cat,
                page=page,
                page_size=page_size,
                actor_id=actor_id,
                event_type=event_type,
                severity=severity,
                outcome=outcome,
                application_id=application_id,
                document_id=document_id,
                event_id=event_id,
                correlation_id=correlation_id,
                date_from=date_from,
                date_to=date_to,
                allowed_target_types=allowed_target_types,
                allowed_application_ids=allowed_application_ids,
            )
        table = self._table_for(cat)
        clauses: List[str] = []
        params: List[Any] = []

        if allowed_target_types is not None:
            if not allowed_target_types:
                clauses.append("1 = 0")
            else:
                ph = ",".join("?" for _ in allowed_target_types)
                clauses.append(f"target_type IN ({ph})")
                params.extend(allowed_target_types)
        if allowed_application_ids is not None:
            if not allowed_application_ids:
                clauses.append("1 = 0")
            else:
                ph = ",".join("?" for _ in allowed_application_ids)
                clauses.append(f"application_id IN ({ph})")
                params.extend(allowed_application_ids)

        if actor_id:
            clauses.append("actor_id = ?")
            params.append(actor_id.strip())
        if event_type and event_type.lower() != "all":
            clauses.append("event_type = ?")
            params.append(event_type.strip())
        if severity and severity.lower() != "all":
            clauses.append("severity = ?")
            params.append(severity.strip().upper())
        if outcome and outcome.lower() != "all":
            clauses.append("outcome = ?")
            params.append(outcome.strip().upper())
        if application_id:
            clauses.append("application_id = ?")
            params.append(application_id.strip())
        if document_id:
            clauses.append("document_id = ?")
            params.append(document_id.strip())
        if event_id:
            clauses.append("event_id = ?")
            params.append(event_id.strip())
        if correlation_id:
            clauses.append("correlation_id = ?")
            params.append(correlation_id.strip())
        if date_from:
            clauses.append("timestamp >= ?")
            params.append(date_from.strip())
        if date_to:
            clauses.append("timestamp <= ?")
            params.append(date_to.strip() + "T23:59:59.999999+00:00" if len(date_to.strip()) == 10 else date_to.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_page = max(1, int(page))
        safe_size = min(100, max(1, int(page_size)))
        offset = (safe_page - 1) * safe_size

        with self._lock, self._connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM {table} {where_sql}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM {table} {where_sql} ORDER BY seq DESC LIMIT ? OFFSET ?",
                params + [safe_size, offset],
            ).fetchall()

        return {
            "events": [self._row_to_event(r) for r in rows],
            "total": total,
            "page": safe_page,
            "pageSize": safe_size,
            "totalPages": max(1, (total + safe_size - 1) // safe_size),
            "retentionPolicy": {
                "businessRetentionDays": BUSINESS_RETENTION_DAYS,
                "securityRetentionDays": SECURITY_RETENTION_DAYS,
            },
        }

    def _query_events_pg(
        self,
        *,
        cat: str,
        page: int,
        page_size: int,
        actor_id: Optional[str],
        event_type: Optional[str],
        severity: Optional[str],
        outcome: Optional[str],
        application_id: Optional[str],
        document_id: Optional[str],
        event_id: Optional[str],
        correlation_id: Optional[str],
        date_from: Optional[str],
        date_to: Optional[str],
        allowed_target_types: Optional[List[str]],
        allowed_application_ids: Optional[List[str]],
    ) -> Dict[str, Any]:
        model = SecurityEvent if cat == "SECURITY" else BusinessAuditEvent
        safe_page = max(1, int(page))
        safe_size = min(100, max(1, int(page_size)))
        offset = (safe_page - 1) * safe_size

        if (allowed_target_types is not None and not allowed_target_types) or (
            allowed_application_ids is not None and not allowed_application_ids
        ):
            return {
                "events": [],
                "total": 0,
                "page": safe_page,
                "pageSize": safe_size,
                "totalPages": 1,
                "retentionPolicy": {
                    "businessRetentionDays": BUSINESS_RETENTION_DAYS,
                    "securityRetentionDays": SECURITY_RETENTION_DAYS,
                },
            }

        clauses: List[Any] = []
        if allowed_target_types is not None:
            clauses.append(model.target_type.in_(allowed_target_types))
        if allowed_application_ids is not None:
            clauses.append(model.application_id.in_(allowed_application_ids))
        if actor_id:
            clauses.append(model.actor_id == actor_id.strip())
        if event_type and event_type.lower() != "all":
            clauses.append(model.event_type == event_type.strip())
        if severity and severity.lower() != "all":
            clauses.append(model.severity == severity.strip().upper())
        if outcome and outcome.lower() != "all":
            clauses.append(model.outcome == outcome.strip().upper())
        if application_id:
            clauses.append(model.application_id == application_id.strip())
        if document_id:
            clauses.append(model.document_id == document_id.strip())
        if event_id:
            clauses.append(model.event_id == event_id.strip())
        if correlation_id:
            clauses.append(model.correlation_id == correlation_id.strip())
        if date_from:
            clauses.append(model.timestamp >= date_from.strip())
        if date_to:
            to_val = date_to.strip()
            if len(to_val) == 10:
                to_val = to_val + "T23:59:59.999999+00:00"
            clauses.append(model.timestamp <= to_val)

        with get_db() as session:
            cnt_stmt = select(func.count()).select_from(model)
            if clauses:
                cnt_stmt = cnt_stmt.where(*clauses)
            total = int(session.execute(cnt_stmt).scalar_one())

            rows_stmt = select(model)
            if clauses:
                rows_stmt = rows_stmt.where(*clauses)
            rows = session.execute(rows_stmt.order_by(model.seq.desc()).limit(safe_size).offset(offset)).scalars().all()

        return {
            "events": [self._pg_row_to_event(r) for r in rows],
            "total": total,
            "page": safe_page,
            "pageSize": safe_size,
            "totalPages": max(1, (total + safe_size - 1) // safe_size),
            "retentionPolicy": {
                "businessRetentionDays": BUSINESS_RETENTION_DAYS,
                "securityRetentionDays": SECURITY_RETENTION_DAYS,
            },
        }

    def get_event_by_id(self, event_id: str) -> Optional[Dict[str, Any]]:
        if self._use_postgres():
            with get_db() as session:
                for model in (BusinessAuditEvent, SecurityEvent):
                    r = session.execute(select(model).where(model.event_id == event_id)).scalar_one_or_none()
                    if r:
                        return self._pg_row_to_event(r)
            return None
        with self._lock, self._connect() as conn:
            for table in ("business_audit_events", "security_events"):
                r = conn.execute(f"SELECT * FROM {table} WHERE event_id = ?", (event_id,)).fetchone()
                if r:
                    return self._row_to_event(r)
        return None

    def verify_integrity(self, limit: int = 1000) -> Dict[str, Any]:
        if self._use_postgres():
            results: Dict[str, Any] = {}
            overall_valid = True
            with get_db() as session:
                for cat, model in (("BUSINESS", BusinessAuditEvent), ("SECURITY", SecurityEvent)):
                    res = PostgresRepository.verify_hash_chain(session, cat)
                    cat_valid = bool(res.get("valid"))
                    broken_seq = res.get("brokenAtSeq")
                    broken_id = None
                    if not cat_valid and broken_seq is not None:
                        broken_id = session.execute(
                            select(model.event_id).where(model.seq == broken_seq)
                        ).scalar_one_or_none()
                    if not cat_valid:
                        overall_valid = False
                    results[cat] = {
                        "valid": cat_valid,
                        "checked": int(res.get("checked") or 0),
                        "brokenAtEventId": broken_id,
                    }

            if not overall_valid:
                recent_fail = False
                try:
                    with get_db() as session:
                        cnt = session.execute(
                            select(func.count())
                            .select_from(SecurityEvent)
                            .where(
                                SecurityEvent.event_type == "audit_integrity_failure",
                                SecurityEvent.created_epoch >= (time.time() - 60.0),
                            )
                        ).scalar_one()
                        recent_fail = int(cnt) > 0
                except Exception:
                    recent_fail = True
                if not recent_fail:
                    try:
                        self.record_event(
                            event_type="audit_integrity_failure",
                            event_category="SECURITY",
                            actor_id="SYSTEM",
                            actor_role="system",
                            target_type="audit_trail",
                            target_id="hash_chain",
                            action="verify_integrity",
                            outcome="FAILURE",
                            severity="CRITICAL",
                            source="SYSTEM",
                            change_summary="Audit hash-chain integrity verification failed.",
                            metadata={"results": results},
                        )
                    except Exception:
                        pass
            return {"valid": overall_valid, "chains": results}

        results = {}
        overall_valid = True
        with self._lock, self._connect() as conn:
            for cat, table in (("BUSINESS", "business_audit_events"), ("SECURITY", "security_events")):
                rows = conn.execute(f"SELECT * FROM {table} ORDER BY seq ASC LIMIT ?", (limit,)).fetchall()
                expected_prev = "0" * 64
                cat_valid = True
                broken_at = None
                for r in rows:
                    if r["prev_hash"] != expected_prev:
                        cat_valid = False
                        broken_at = r["event_id"]
                        break
                    hash_input = "|".join([
                        r["event_id"], r["event_type"], r["event_category"], r["timestamp"],
                        r["actor_id"], r["actor_role"], r["target_type"], r["target_id"],
                        str(r["application_id"] or ""), str(r["document_id"] or ""),
                        r["action"], r["outcome"], r["severity"], r["correlation_id"],
                        str(r["change_summary"] or ""), r["before_state_json"],
                        r["after_state_json"], r["metadata_json"], r["prev_hash"],
                    ])
                    computed = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()
                    if computed != r["event_hash"]:
                        cat_valid = False
                        broken_at = r["event_id"]
                        break
                    expected_prev = r["event_hash"]
                if not cat_valid:
                    overall_valid = False
                results[cat] = {"valid": cat_valid, "checked": len(rows), "brokenAtEventId": broken_at}

        if not overall_valid:
            recent_fail = False
            try:
                with self._lock, self._connect() as conn:
                    cnt = conn.execute(
                        "SELECT COUNT(*) FROM security_events WHERE event_type = 'audit_integrity_failure' AND created_epoch >= ?",
                        (time.time() - 60.0,),
                    ).fetchone()[0]
                    recent_fail = int(cnt) > 0
            except Exception:
                recent_fail = True
            if not recent_fail:
                try:
                    self.record_event(
                        event_type="audit_integrity_failure",
                        event_category="SECURITY",
                        actor_id="SYSTEM",
                        actor_role="system",
                        target_type="audit_trail",
                        target_id="hash_chain",
                        action="verify_integrity",
                        outcome="FAILURE",
                        severity="CRITICAL",
                        source="SYSTEM",
                        change_summary="Audit hash-chain integrity verification failed.",
                        metadata={"results": results},
                    )
                except Exception:
                    pass
        return {"valid": overall_valid, "chains": results}

    def place_legal_hold(self, target_type: str, target_id: str, reason: str, placed_by: str) -> Dict[str, Any]:
        tt = (target_type or "").strip().lower()
        if tt not in {"application", "user", "event"}:
            raise ValueError("targetType must be application, user, or event.")
        tid = (target_id or "").strip()
        if not tid:
            raise ValueError("targetId is required.")
        clean_reason = str(redact_audit_payload(reason or ""))[:300]
        now_iso = datetime.now(timezone.utc).isoformat()
        hold_id = f"hold-{secrets.token_hex(6)}"

        if self._use_postgres():
            with get_db() as session:
                kwargs: Dict[str, Any] = {
                    "id": hold_id,
                    "target_id": tid,
                    "reason": clean_reason,
                    "placed_by": str(placed_by),
                    "created_at": now_iso,
                    "active": True,
                }
                if tt == "application":
                    kwargs["target_type"] = "application"
                    kwargs["application_id"] = tid
                elif tt == "user":
                    kwargs["target_type"] = "user"
                    kwargs["user_id"] = tid
                else:
                    biz = session.execute(
                        select(BusinessAuditEvent.event_id).where(BusinessAuditEvent.event_id == tid)
                    ).scalar_one_or_none()
                    if biz:
                        kwargs["target_type"] = "business_audit_event"
                        kwargs["business_audit_event_id"] = tid
                    else:
                        sec = session.execute(
                            select(SecurityEvent.event_id).where(SecurityEvent.event_id == tid)
                        ).scalar_one_or_none()
                        if sec:
                            kwargs["target_type"] = "security_event"
                            kwargs["security_event_id"] = tid
                        else:
                            aud_seq = session.execute(
                                select(AuditEvent.seq).where(AuditEvent.id == tid)
                            ).scalar_one_or_none()
                            if aud_seq is None:
                                raise ValueError(f"Event '{tid}' not found for legal hold.")
                            kwargs["target_type"] = "audit_event"
                            kwargs["audit_event_seq"] = int(aud_seq)
                session.add(LegalHold(**kwargs))
                session.flush()
                session.add(
                    LegalHoldHistory(
                        hold_id=hold_id,
                        action="PLACED",
                        actor_id=str(placed_by),
                        reason=clean_reason or "Legal hold placed",
                    )
                )
            return {
                "id": hold_id,
                "targetType": tt,
                "targetId": tid,
                "reason": clean_reason,
                "placedBy": str(placed_by),
                "createdAt": now_iso,
                "active": True,
            }

        hold = {
            "id": hold_id,
            "targetType": tt,
            "targetId": tid,
            "reason": clean_reason,
            "placedBy": str(placed_by),
            "createdAt": now_iso,
            "active": True,
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO legal_holds (id, target_type, target_id, reason, placed_by, created_at, active) VALUES (?, ?, ?, ?, ?, ?, 1)",
                (hold["id"], hold["targetType"], hold["targetId"], hold["reason"], hold["placedBy"], hold["createdAt"]),
            )
        return hold

    def list_legal_holds(self, active_only: bool = True) -> List[Dict[str, Any]]:
        if self._use_postgres():
            with get_db() as session:
                stmt = select(LegalHold)
                if active_only:
                    stmt = stmt.where(LegalHold.active.is_(True))
                rows = session.execute(stmt.order_by(LegalHold.created_at.desc())).scalars().all()
            out: List[Dict[str, Any]] = []
            for r in rows:
                tt = "event" if r.target_type in {"business_audit_event", "security_event", "audit_event"} else r.target_type
                tid = (
                    r.target_id
                    or r.application_id
                    or r.user_id
                    or r.business_audit_event_id
                    or r.security_event_id
                    or (str(r.audit_event_seq) if r.audit_event_seq is not None else "")
                )
                out.append(
                    {
                        "id": r.id,
                        "targetType": tt,
                        "targetId": tid,
                        "reason": r.reason,
                        "placedBy": r.placed_by,
                        "createdAt": r.created_at,
                        "active": bool(r.active),
                    }
                )
            return out

        where = "WHERE active = 1" if active_only else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM legal_holds {where} ORDER BY created_at DESC").fetchall()
        return [
            {
                "id": r["id"],
                "targetType": r["target_type"],
                "targetId": r["target_id"],
                "reason": r["reason"],
                "placedBy": r["placed_by"],
                "createdAt": r["created_at"],
                "active": bool(r["active"]),
            }
            for r in rows
        ]

    def release_legal_hold(self, hold_id: str) -> bool:
        if self._use_postgres():
            with get_db() as session:
                hold = session.execute(
                    select(LegalHold).where(LegalHold.id == hold_id, LegalHold.active.is_(True)).with_for_update()
                ).scalar_one_or_none()
                if not hold:
                    return False
                hold.active = False
                hold.released_at = datetime.now(timezone.utc)
                hold.released_by = "SYSTEM"
                hold.release_reason = "Released"
                session.add(
                    LegalHoldHistory(
                        hold_id=hold.id,
                        action="RELEASED",
                        actor_id="SYSTEM",
                        reason="Released",
                    )
                )
                return True
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE legal_holds SET active = 0 WHERE id = ? AND active = 1", (hold_id,))
            return int(cur.rowcount or 0) > 0

    def enforce_retention(
        self,
        *,
        event_category: str = "BUSINESS",
        retention_days: Optional[int] = None,
        dry_run: bool = True,
        actor_id: str = "SYSTEM",
    ) -> Dict[str, Any]:
        cat = "SECURITY" if (event_category or "").upper() == "SECURITY" else "BUSINESS"
        min_days = MIN_SECURITY_RETENTION_DAYS if cat == "SECURITY" else MIN_BUSINESS_RETENTION_DAYS
        default_days = SECURITY_RETENTION_DAYS if cat == "SECURITY" else BUSINESS_RETENTION_DAYS
        days = int(retention_days if retention_days is not None else default_days)
        if days < min_days:
            raise ValueError(
                f"Retention period for {cat} logs cannot be shortened below the {min_days}-day minimum."
            )

        cutoff_epoch = time.time() - (days * 86400)
        holds = self.list_legal_holds(active_only=True)
        held_apps = {h["targetId"] for h in holds if h["targetType"] == "application"}
        held_users = {h["targetId"] for h in holds if h["targetType"] == "user"}
        held_events = {h["targetId"] for h in holds if h["targetType"] == "event"}

        eligible_ids: List[str] = []
        preserved_by_hold = 0
        deleted_count = 0

        if self._use_postgres():
            model = SecurityEvent if cat == "SECURITY" else BusinessAuditEvent
            with get_db() as session:
                rows = session.execute(
                    select(model.event_id, model.actor_id, model.target_id, model.application_id).where(
                        model.created_epoch < cutoff_epoch
                    )
                ).all()
                for ev_id, ev_actor_id, ev_target_id, ev_app_id in rows:
                    is_held = (
                        ev_id in held_events
                        or ev_actor_id in held_users
                        or ev_target_id in held_apps
                        or (ev_app_id and ev_app_id in held_apps)
                    )
                    if is_held:
                        preserved_by_hold += 1
                    else:
                        eligible_ids.append(ev_id)

                if not dry_run and eligible_ids:
                    for i in range(0, len(eligible_ids), 200):
                        chunk = eligible_ids[i:i + 200]
                        res = session.execute(delete(model).where(model.event_id.in_(chunk)))
                        deleted_count += int(res.rowcount or 0)
            return {
                "eventCategory": cat,
                "retentionDays": days,
                "dryRun": dry_run,
                "eligibleCount": len(eligible_ids),
                "deletedCount": deleted_count,
                "preservedByLegalHold": preserved_by_hold,
            }

        table = self._table_for(cat)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT event_id, actor_id, target_id, application_id FROM {table} WHERE created_epoch < ?",
                (cutoff_epoch,),
            ).fetchall()
            for r in rows:
                is_held = (
                    r["event_id"] in held_events
                    or r["actor_id"] in held_users
                    or r["target_id"] in held_apps
                    or (r["application_id"] and r["application_id"] in held_apps)
                )
                if is_held:
                    preserved_by_hold += 1
                else:
                    eligible_ids.append(r["event_id"])

            deleted_count = 0
            if not dry_run and eligible_ids:
                for i in range(0, len(eligible_ids), 200):
                    chunk = eligible_ids[i:i + 200]
                    ph = ",".join("?" for _ in chunk)
                    cur = conn.execute(f"DELETE FROM {table} WHERE event_id IN ({ph})", chunk)
                    deleted_count += int(cur.rowcount or 0)

        return {
            "eventCategory": cat,
            "retentionDays": days,
            "dryRun": dry_run,
            "eligibleCount": len(eligible_ids),
            "deletedCount": deleted_count,
            "preservedByLegalHold": preserved_by_hold,
        }

    def _row_to_alert(self, r: sqlite3.Row) -> Dict[str, Any]:
        keys = set(r.keys())
        return {
            "id": r["id"],
            "alertType": r["alert_type"],
            "title": r["title"],
            "severity": r["severity"],
            "actorId": r["actor_id"],
            "correlationId": r["correlation_id"],
            "details": json.loads(r["details_json"]),
            "createdAt": r["created_at"],
            "acknowledged": bool(r["acknowledged"]),
            "status": r["status"] if "status" in keys else ("ACKNOWLEDGED" if r["acknowledged"] else "OPEN"),
            "assignedTo": r["assigned_to"] if "assigned_to" in keys else None,
            "resolutionNote": r["resolution_note"] if "resolution_note" in keys else None,
            "resolvedAt": r["resolved_at"] if "resolved_at" in keys else None,
            "history": json.loads(r["history_json"]) if "history_json" in keys and r["history_json"] else [],
            "version": int(r["version"]) if "version" in keys and r["version"] is not None else 1,
        }

    @staticmethod
    def _pg_row_to_alert(session: Session, r: SecurityAlert) -> Dict[str, Any]:
        hist_rows = session.execute(
            select(SecurityAlertHistory)
            .where(SecurityAlertHistory.alert_id == r.id)
            .order_by(SecurityAlertHistory.id.asc())
        ).scalars().all()
        history = [
            {
                "action": h.action,
                "actorId": h.actor_id,
                "previousStatus": h.previous_status,
                "newStatus": h.new_status,
                "assignedTo": h.assigned_to,
                "note": h.note,
                "timestamp": h.created_at,
                "version": int(h.version),
            }
            for h in hist_rows
        ]
        return {
            "id": r.id,
            "alertType": r.alert_type,
            "title": r.title,
            "severity": r.severity,
            "actorId": r.actor_id,
            "correlationId": r.correlation_id,
            "details": dict(r.details_json or {}),
            "createdAt": r.created_at,
            "acknowledged": bool(r.acknowledged),
            "status": r.status or ("ACKNOWLEDGED" if r.acknowledged else "OPEN"),
            "assignedTo": r.assigned_to,
            "resolutionNote": r.resolution_note,
            "resolvedAt": r.resolved_at,
            "history": history,
            "version": int(r.version or 1),
        }

    def list_alerts(
        self,
        limit: int = 50,
        severity: Optional[str] = None,
        alert_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        safe_limit = min(200, max(1, int(limit)))
        if self._use_postgres():
            with get_db() as session:
                stmt = select(SecurityAlert)
                if severity and severity.lower() != "all":
                    stmt = stmt.where(SecurityAlert.severity == severity.strip().upper())
                if alert_type and alert_type.lower() != "all":
                    stmt = stmt.where(SecurityAlert.alert_type == alert_type.strip())
                if status and status.lower() != "all":
                    stmt = stmt.where(SecurityAlert.status == status.strip().upper())
                rows = session.execute(stmt.order_by(SecurityAlert.created_epoch.desc()).limit(safe_limit)).scalars().all()
                return [self._pg_row_to_alert(session, r) for r in rows]

        clauses: List[str] = []
        params: List[Any] = []
        if severity and severity.lower() != "all":
            clauses.append("severity = ?")
            params.append(severity.strip().upper())
        if alert_type and alert_type.lower() != "all":
            clauses.append("alert_type = ?")
            params.append(alert_type.strip())
        if status and status.lower() != "all":
            clauses.append("status = ?")
            params.append(status.strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(safe_limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM security_alerts {where_sql} ORDER BY created_epoch DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_alert(r) for r in rows]

    def get_alert_by_id(self, alert_id: str) -> Optional[Dict[str, Any]]:
        if self._use_postgres():
            with get_db() as session:
                r = session.get(SecurityAlert, alert_id)
                return self._pg_row_to_alert(session, r) if r else None
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM security_alerts WHERE id = ?", (alert_id,)).fetchone()
        return self._row_to_alert(r) if r else None

    def update_alert_incident(
        self,
        alert_id: str,
        *,
        action: str,
        actor_id: str,
        note: Optional[str] = None,
        assigned_to: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        now_iso = datetime.now(timezone.utc).isoformat()
        if self._use_postgres():
            with get_db() as session:
                r = session.execute(
                    select(SecurityAlert).where(SecurityAlert.id == alert_id).with_for_update()
                ).scalar_one_or_none()
                if not r:
                    return None
                cur_version = int(r.version or 1)
                if expected_version is not None and cur_version != int(expected_version):
                    raise ValueError("CONFLICT: Security alert was modified by another administrator.")
                prev_status = r.status or "OPEN"
                new_status = prev_status
                ack = bool(r.acknowledged)
                cur_assigned = r.assigned_to
                res_note = r.resolution_note
                res_at = r.resolved_at

                if action == "acknowledge":
                    ack = True
                    if prev_status == "OPEN":
                        new_status = "ACKNOWLEDGED"
                elif action == "assign":
                    cur_assigned = assigned_to
                elif action == "resolve":
                    new_status = "RESOLVED"
                    res_note = str(redact_audit_payload(note or ""))[:400]
                    res_at = now_iso
                elif action == "reopen":
                    new_status = "OPEN"
                    res_at = None
                elif action == "note":
                    pass

                r.acknowledged = ack
                r.status = new_status
                r.assigned_to = cur_assigned
                r.resolution_note = res_note
                r.resolved_at = res_at
                r.version = cur_version + 1
                session.add(
                    SecurityAlertHistory(
                        alert_id=r.id,
                        action=action,
                        actor_id=actor_id,
                        previous_status=prev_status,
                        new_status=new_status,
                        assigned_to=cur_assigned,
                        note=str(redact_audit_payload(note or ""))[:300] or None,
                        version=cur_version + 1,
                        created_at=now_iso,
                    )
                )
                session.flush()
                return self._pg_row_to_alert(session, r)

        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM security_alerts WHERE id = ?", (alert_id,)).fetchone()
            if not r:
                return None
            keys = set(r.keys())
            cur_version = int(r["version"]) if "version" in keys and r["version"] is not None else 1
            if expected_version is not None and cur_version != int(expected_version):
                raise ValueError("CONFLICT: Security alert was modified by another administrator.")
            history = json.loads(r["history_json"] or "[]")
            prev_status = r["status"] or "OPEN"
            new_status = prev_status
            ack = int(r["acknowledged"])
            cur_assigned = r["assigned_to"]
            res_note = r["resolution_note"]
            res_at = r["resolved_at"]

            if action == "acknowledge":
                ack = 1
                if prev_status == "OPEN":
                    new_status = "ACKNOWLEDGED"
            elif action == "assign":
                cur_assigned = assigned_to
            elif action == "resolve":
                new_status = "RESOLVED"
                res_note = str(redact_audit_payload(note or ""))[:400]
                res_at = now_iso
            elif action == "reopen":
                new_status = "OPEN"
                res_at = None
            elif action == "note":
                pass

            history.append({
                "action": action,
                "actorId": actor_id,
                "previousStatus": prev_status,
                "newStatus": new_status,
                "assignedTo": cur_assigned,
                "note": str(redact_audit_payload(note or ""))[:300] or None,
                "timestamp": now_iso,
                "version": cur_version + 1,
            })
            cur = conn.execute(
                """
                UPDATE security_alerts
                SET acknowledged = ?, status = ?, assigned_to = ?, resolution_note = ?, resolved_at = ?, history_json = ?, version = ?
                WHERE id = ? AND version = ?
                """,
                (ack, new_status, cur_assigned, res_note, res_at, json.dumps(history), cur_version + 1, alert_id, cur_version),
            )
            if cur.rowcount == 0:
                raise ValueError("CONFLICT: Security alert was modified concurrently.")
            updated = conn.execute("SELECT * FROM security_alerts WHERE id = ?", (alert_id,)).fetchone()
        return self._row_to_alert(updated) if updated else None

    def restore_alert_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """Compensating rollback for security_alerts when a cross-store audit write fails."""
        if self._use_postgres():
            with get_db() as session:
                r = session.execute(
                    select(SecurityAlert).where(SecurityAlert.id == snapshot["id"]).with_for_update()
                ).scalar_one_or_none()
                if r:
                    r.acknowledged = bool(snapshot.get("acknowledged"))
                    r.status = snapshot.get("status", "OPEN")
                    r.assigned_to = snapshot.get("assignedTo")
                    r.resolution_note = snapshot.get("resolutionNote")
                    r.resolved_at = snapshot.get("resolvedAt")
                    r.version = int(snapshot.get("version") or 1)
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE security_alerts
                SET acknowledged = ?, status = ?, assigned_to = ?, resolution_note = ?, resolved_at = ?, history_json = ?, version = ?
                WHERE id = ?
                """,
                (
                    1 if snapshot.get("acknowledged") else 0,
                    snapshot.get("status", "OPEN"),
                    snapshot.get("assignedTo"),
                    snapshot.get("resolutionNote"),
                    snapshot.get("resolvedAt"),
                    json.dumps(snapshot.get("history") or []),
                    int(snapshot.get("version") or 1),
                    snapshot["id"],
                ),
            )

    @staticmethod
    def _pg_row_to_notification(r: SecurityNotification) -> Dict[str, Any]:
        return {
            "id": r.id,
            "alertId": r.alert_id,
            "recipient": r.recipient,
            "channel": r.channel,
            "status": r.status,
            "attempts": int(r.attempts),
            "lastError": r.last_error,
            "createdAt": r.created_at,
            "deliveredAt": r.delivered_at,
        }

    def claim_notification_delivery(
        self,
        *,
        alert_id: str,
        recipient: str,
        channel: str = "email",
    ) -> Optional[Dict[str, Any]]:
        """Atomically claim a notification slot as PENDING if not already ACCEPTED/DELIVERED/PENDING."""
        if self._use_postgres():
            with get_db() as session:
                active_states = ["PENDING", "PROCESSING", "RETRY_SCHEDULED", "ACCEPTED", "DELIVERED"]
                existing = session.execute(
                    select(SecurityNotification.id).where(
                        SecurityNotification.alert_id == alert_id,
                        SecurityNotification.recipient == recipient,
                        SecurityNotification.channel == channel,
                        SecurityNotification.status.in_(active_states),
                    )
                ).scalar_one_or_none()
                if existing:
                    return None
                row = PostgresRepository.enqueue_security_notification_tx(
                    session,
                    alert_id=alert_id,
                    recipient=recipient,
                    channel=channel,
                    return_none_if_exists=True,
                )
                return self._pg_row_to_notification(row) if row else None

        now_iso = datetime.now(timezone.utc).isoformat()
        nid = f"ntf-{secrets.token_hex(6)}"
        with self._lock, self._connect() as conn:
            cnt = conn.execute(
                """
                SELECT COUNT(*) FROM security_notifications
                WHERE alert_id = ? AND recipient = ? AND status IN ('PENDING', 'ACCEPTED', 'DELIVERED')
                """,
                (alert_id, recipient),
            ).fetchone()[0]
            if int(cnt) > 0:
                return None
            conn.execute(
                """
                INSERT INTO security_notifications (id, alert_id, recipient, channel, status, attempts, last_error, created_at, delivered_at)
                VALUES (?, ?, ?, ?, 'PENDING', 0, NULL, ?, NULL)
                """,
                (nid, alert_id, recipient, channel, now_iso),
            )
        return {
            "id": nid,
            "alertId": alert_id,
            "recipient": recipient,
            "channel": channel,
            "status": "PENDING",
            "attempts": 0,
            "lastError": None,
            "createdAt": now_iso,
            "deliveredAt": None,
        }

    def finalize_notification_delivery(
        self,
        notification_id: str,
        *,
        status: str,
        attempts: int,
        last_error: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        delivered_at = now_iso if status in {"ACCEPTED", "DELIVERED"} else None
        clean_err = str(redact_audit_payload(last_error or ""))[:200] or None
        if self._use_postgres():
            with get_db() as session:
                r = session.execute(
                    select(SecurityNotification).where(SecurityNotification.id == notification_id).with_for_update()
                ).scalar_one()
                r.status = status
                r.attempts = attempts
                r.last_error = clean_err
                if status == "ACCEPTED":
                    r.accepted_at = now_iso
                if status in {"ACCEPTED", "DELIVERED"}:
                    r.delivered_at = delivered_at
                session.flush()
                return self._pg_row_to_notification(r)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE security_notifications
                SET status = ?, attempts = ?, last_error = ?, delivered_at = ?
                WHERE id = ?
                """,
                (status, attempts, clean_err, delivered_at, notification_id),
            )
            r = conn.execute("SELECT * FROM security_notifications WHERE id = ?", (notification_id,)).fetchone()
        return {
            "id": r["id"],
            "alertId": r["alert_id"],
            "recipient": r["recipient"],
            "channel": r["channel"],
            "status": r["status"],
            "attempts": int(r["attempts"]),
            "lastError": r["last_error"],
            "createdAt": r["created_at"],
            "deliveredAt": r["delivered_at"],
        }

    def record_notification_delivery(
        self,
        *,
        alert_id: str,
        recipient: str,
        channel: str,
        status: str,
        attempts: int,
        last_error: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        nid = f"ntf-{secrets.token_hex(6)}"
        delivered_at = now_iso if status in {"ACCEPTED", "DELIVERED"} else None
        clean_err = str(redact_audit_payload(last_error or ""))[:200] or None
        if self._use_postgres():
            with get_db() as session:
                row = SecurityNotification(
                    id=nid,
                    alert_id=alert_id,
                    recipient=recipient,
                    channel=channel,
                    status=status,
                    attempts=attempts,
                    last_error=clean_err,
                    created_at=now_iso,
                    accepted_at=now_iso if status == "ACCEPTED" else None,
                    delivered_at=delivered_at,
                )
                session.add(row)
                session.flush()
                return self._pg_row_to_notification(row)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO security_notifications (id, alert_id, recipient, channel, status, attempts, last_error, created_at, delivered_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (nid, alert_id, recipient, channel, status, attempts, clean_err, now_iso, delivered_at),
            )
        return {
            "id": nid,
            "alertId": alert_id,
            "recipient": recipient,
            "channel": channel,
            "status": status,
            "attempts": attempts,
            "lastError": clean_err,
            "createdAt": now_iso,
            "deliveredAt": delivered_at,
        }

    def has_recent_notification(self, alert_id: str, recipient: str) -> bool:
        if self._use_postgres():
            with get_db() as session:
                cnt = session.execute(
                    select(func.count())
                    .select_from(SecurityNotification)
                    .where(
                        SecurityNotification.alert_id == alert_id,
                        SecurityNotification.recipient == recipient,
                        SecurityNotification.status.in_(["PENDING", "PROCESSING", "RETRY_SCHEDULED", "ACCEPTED", "DELIVERED"]),
                    )
                ).scalar_one()
            return int(cnt) > 0
        with self._lock, self._connect() as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM security_notifications WHERE alert_id = ? AND recipient = ? AND status IN ('PENDING', 'ACCEPTED', 'DELIVERED')",
                (alert_id, recipient),
            ).fetchone()[0]
        return int(cnt) > 0

    def list_pending_notifications(self, max_attempts: int = 3, limit: int = 50) -> List[Dict[str, Any]]:
        safe_limit = min(200, max(1, int(limit)))
        if self._use_postgres():
            with get_db() as session:
                rows = session.execute(
                    select(SecurityNotification)
                    .where(
                        SecurityNotification.status == "PENDING",
                        SecurityNotification.attempts < max_attempts,
                    )
                    .order_by(SecurityNotification.created_at.asc())
                    .limit(safe_limit)
                ).scalars().all()
                return [self._pg_row_to_notification(r) for r in rows]
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM security_notifications
                WHERE status = 'PENDING' AND attempts < ?
                ORDER BY created_at ASC LIMIT ?
                """,
                (max_attempts, min(200, max(1, int(limit)))),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "alertId": r["alert_id"],
                "recipient": r["recipient"],
                "channel": r["channel"],
                "status": r["status"],
                "attempts": int(r["attempts"]),
                "lastError": r["last_error"],
                "createdAt": r["created_at"],
                "deliveredAt": r["delivered_at"],
            }
            for r in rows
        ]

    def list_notifications(self, limit: int = 50) -> List[Dict[str, Any]]:
        safe_limit = min(200, max(1, int(limit)))
        if self._use_postgres():
            with get_db() as session:
                rows = session.execute(
                    select(SecurityNotification)
                    .order_by(SecurityNotification.created_at.desc())
                    .limit(safe_limit)
                ).scalars().all()
                return [self._pg_row_to_notification(r) for r in rows]
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM security_notifications ORDER BY created_at DESC LIMIT ?",
                (min(200, max(1, int(limit))),),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "alertId": r["alert_id"],
                "recipient": r["recipient"],
                "channel": r["channel"],
                "status": r["status"],
                "attempts": int(r["attempts"]),
                "lastError": r["last_error"],
                "createdAt": r["created_at"],
                "deliveredAt": r["delivered_at"],
            }
            for r in rows
        ]

    def export_csv(self, *, event_category: str = "BUSINESS", **filters: Any) -> str:
        data = self.query_events(event_category=event_category, page=1, page_size=100, **filters)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Event ID", "Category", "Event Type", "Timestamp (UTC)", "Actor ID", "Actor Role",
            "Target Type", "Target ID", "Application ID", "Document ID", "Action",
            "Outcome", "Severity", "Correlation ID", "Change Summary", "Event Hash",
        ])
        def _safe_cell(val: Any) -> str:
            s = _csv_safe(re.sub(r"[\r\n]+", " ", "" if val is None else str(val)))
            if s.lstrip() and s.lstrip()[0] in ("=", "+", "-", "@"):
                return "'" + s
            return s

        for ev in data["events"]:
            writer.writerow([
                _safe_cell(ev["eventId"]),
                _safe_cell(ev["eventCategory"]),
                _safe_cell(ev["eventType"]),
                _safe_cell(ev["timestamp"]),
                _safe_cell(ev["actorId"]),
                _safe_cell(ev["actorRole"]),
                _safe_cell(ev["targetType"]),
                _safe_cell(ev["targetId"]),
                _safe_cell(ev.get("applicationId") or ""),
                _safe_cell(ev.get("documentId") or ""),
                _safe_cell(ev["action"]),
                _safe_cell(ev["outcome"]),
                _safe_cell(ev["severity"]),
                _safe_cell(ev["correlationId"]),
                _safe_cell(ev["changeSummary"]),
                _safe_cell(ev["eventHash"]),
            ])
        return buf.getvalue()
