import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, or_, select, text

from db.database import get_database_url, get_db
from db.models import AuditActorLabel, AuditEvent
from db.repository import PostgresRepository


DEFAULT_AUDIT_RETENTION_DAYS = int(os.getenv("AUDIT_RETENTION_DAYS", "365"))
_SENSITIVE_KEY_RX = re.compile(
    r"(password|passwd|secret|token|otp|jwt|csrf|api[_-]?key|authorization|cookie|file[_-]?bytes|content|ssn|aadhaar|pan)",
    re.IGNORECASE,
)


def sanitise_ip(raw_ip: Optional[str]) -> str:
    ip = (raw_ip or "").strip()
    if not ip or ip == "unknown":
        return "unknown"
    if ip in {"127.0.0.1", "::1", "testclient"}:
        return ip
    if "." in ip:
        parts = ip.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
    if ":" in ip:
        parts = ip.split(":")
        return ":".join(parts[:3]) + "::/48"
    return "masked"


def sanitise_user_agent(raw_ua: Optional[str]) -> str:
    ua = re.sub(r"[\r\n\t\x00-\x1f\x7f]", " ", (raw_ua or "").strip())
    return ua[:120]


def redact_details(details: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(details, dict):
        return {}
    clean: Dict[str, Any] = {}
    for k, v in details.items():
        key_str = str(k)
        if _SENSITIVE_KEY_RX.search(key_str):
            clean[key_str] = "[REDACTED]"
        elif isinstance(v, dict):
            clean[key_str] = redact_details(v)
        elif isinstance(v, list):
            clean[key_str] = [
                redact_details(item) if isinstance(item, dict) else str(item)[:160]
                for item in v[:25]
            ]
        elif isinstance(v, str):
            val = re.sub(r"AIza[0-9A-Za-z_-]{16,}", "[REDACTED_KEY]", v)
            val = re.sub(r"sk-[0-9A-Za-z]{16,}", "[REDACTED_KEY]", val)
            val = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer [REDACTED]", val, flags=re.IGNORECASE)
            clean[key_str] = val[:300]
        else:
            clean[key_str] = v
    return clean


def _csv_safe(val: Any) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


class AuditTrailStore:
    """
    Append-only business activity audit trail with SHA-256 hash chaining,
    strict secret/PII redaction, idempotency deduplication, pagination, CSV export,
    and account-deletion actor pseudonymisation.
    Uses PostgreSQL when get_database_url() is configured (unless an explicit
    non-default SQLite path is passed, e.g. in isolated unit tests).
    """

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
        # Use DELETE journal mode (rollback journal) instead of WAL to avoid -shm mmap SIGBUS on Docker bind mounts
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_actor_labels (
                    actor_id TEXT PRIMARY KEY,
                    display_label TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE NOT NULL,
                    timestamp TEXT NOT NULL,
                    created_epoch REAL NOT NULL,
                    actor_id TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    category TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    result TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    ip_sanitised TEXT NOT NULL DEFAULT 'unknown',
                    user_agent_sanitised TEXT NOT NULL DEFAULT '',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    idempotency_key TEXT UNIQUE,
                    prev_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(created_epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_events(actor_id);
                CREATE INDEX IF NOT EXISTS idx_audit_cat_act ON audit_events(category, action);
                CREATE INDEX IF NOT EXISTS idx_audit_result ON audit_events(result);
                """
            )

    def record_event(
        self,
        *,
        actor_id: str,
        actor_label: str,
        actor_role: str,
        category: str,
        action: str,
        target_type: str,
        target_id: str,
        result: str = "SUCCESS",
        correlation_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        timestamp: Optional[str] = None,
        event_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        norm_result = (result or "SUCCESS").strip().upper()
        if norm_result not in {"SUCCESS", "FAILURE", "DENIED"}:
            norm_result = "SUCCESS"

        now_epoch = time.time()
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        eid = event_id or f"aud-{uuid.uuid4().hex[:12]}"
        corr = (correlation_id or f"req-{uuid.uuid4().hex[:10]}")[:64]
        safe_ip = sanitise_ip(ip_address)
        safe_ua = sanitise_user_agent(user_agent)
        safe_details = redact_details(details)
        details_json = json.dumps(safe_details, sort_keys=True)
        safe_actor_id = (actor_id or "anonymous")[:64]
        safe_label = (actor_label or safe_actor_id)[:160]
        safe_role = (actor_role or "unknown")[:32].lower()

        if self._use_postgres():
            return self._record_event_pg(
                safe_actor_id=safe_actor_id,
                safe_label=safe_label,
                safe_role=safe_role,
                category=category,
                action=action,
                target_type=target_type,
                target_id=str(target_id),
                norm_result=norm_result,
                corr=corr,
                safe_ip=safe_ip,
                safe_ua=safe_ua,
                safe_details=safe_details,
                idempotency_key=idempotency_key,
            )

        with self._lock, self._connect() as conn:
            if idempotency_key:
                existing = conn.execute(
                    "SELECT * FROM audit_events WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing:
                    return self._row_to_dict(existing, safe_label)

            # Update display label if not pseudonymised
            cur_label = conn.execute(
                "SELECT display_label FROM audit_actor_labels WHERE actor_id = ?",
                (safe_actor_id,),
            ).fetchone()
            if not cur_label or not str(cur_label["display_label"]).startswith("Deleted User ("):
                conn.execute(
                    """
                    INSERT INTO audit_actor_labels (actor_id, display_label, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(actor_id) DO UPDATE SET display_label = excluded.display_label, updated_at = excluded.updated_at
                    """,
                    (safe_actor_id, safe_label, ts),
                )
            else:
                safe_label = str(cur_label["display_label"])

            last_row = conn.execute(
                "SELECT event_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(last_row["event_hash"]) if last_row else "0" * 64
            chain_payload = "|".join([
                ts, safe_actor_id, safe_role, category, action,
                target_type, str(target_id), norm_result, details_json, prev_hash,
            ])
            event_hash = hashlib.sha256(chain_payload.encode("utf-8")).hexdigest()

            conn.execute(
                """
                INSERT INTO audit_events (
                    id, timestamp, created_epoch, actor_id, actor_role, category, action,
                    target_type, target_id, result, correlation_id, ip_sanitised,
                    user_agent_sanitised, details_json, idempotency_key, prev_hash, event_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid, ts, now_epoch, safe_actor_id, safe_role, category, action,
                    target_type, str(target_id), norm_result, corr, safe_ip,
                    safe_ua, details_json, idempotency_key, prev_hash, event_hash,
                ),
            )
            row = conn.execute("SELECT * FROM audit_events WHERE id = ?", (eid,)).fetchone()
            return self._row_to_dict(row, safe_label)

    def _record_event_pg(
        self,
        *,
        safe_actor_id: str,
        safe_label: str,
        safe_role: str,
        category: str,
        action: str,
        target_type: str,
        target_id: str,
        norm_result: str,
        corr: str,
        safe_ip: str,
        safe_ua: str,
        safe_details: Dict[str, Any],
        idempotency_key: Optional[str],
    ) -> Dict[str, Any]:
        with get_db() as session:
            if idempotency_key:
                existing = session.execute(
                    select(AuditEvent).where(AuditEvent.idempotency_key == idempotency_key)
                ).scalar_one_or_none()
                if existing:
                    lbl = session.get(AuditActorLabel, existing.actor_id)
                    label_str = lbl.display_label if lbl else safe_label
                    return self._pg_row_to_dict(existing, label_str)

            cur_label = session.get(AuditActorLabel, safe_actor_id)
            if cur_label is None:
                session.add(
                    AuditActorLabel(
                        actor_id=safe_actor_id,
                        display_label=safe_label,
                        pseudonymised=False,
                    )
                )
                session.flush()
            elif not cur_label.pseudonymised and not str(cur_label.display_label).startswith("Deleted User ("):
                cur_label.display_label = safe_label
                session.flush()
            else:
                safe_label = str(cur_label.display_label)

            meta_for_pg = dict(safe_details)
            meta_for_pg["_category"] = category
            meta_for_pg["_correlation_id"] = corr
            meta_for_pg["_ip_sanitised"] = safe_ip
            meta_for_pg["_user_agent_sanitised"] = safe_ua

            eid = PostgresRepository.record_audit_store_event_tx(
                session,
                actor_id=safe_actor_id,
                actor_role=safe_role,
                category=category,
                action=action,
                target_type=target_type,
                target_id=target_id,
                outcome=norm_result,
                metadata=meta_for_pg,
                idempotency_key=idempotency_key,
            )
            row = session.execute(select(AuditEvent).where(AuditEvent.id == eid)).scalar_one()
            return self._pg_row_to_dict(row, safe_label)

    @staticmethod
    def _pg_row_to_dict(row: AuditEvent, actor_label: str) -> Dict[str, Any]:
        try:
            meta = json.loads(row.metadata_json or "{}")
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        category = str(meta.get("_category") or "")
        corr = str(meta.get("_correlation_id") or "")
        ip_val = str(meta.get("_ip_sanitised") or "unknown")
        ua_val = str(meta.get("_user_agent_sanitised") or "")
        details = {
            k: v
            for k, v in meta.items()
            if k not in {"_category", "_correlation_id", "_ip_sanitised", "_user_agent_sanitised"}
        }
        return {
            "id": row.id,
            "timestamp": row.timestamp,
            "actorId": row.actor_id,
            "actorEmail": actor_label,
            "actorRole": row.actor_role,
            "category": category,
            "action": row.action,
            "targetType": row.target_type,
            "targetId": row.target_id,
            "outcome": row.outcome.lower(),
            "result": row.outcome,
            "correlationId": corr,
            "ipAddress": ip_val,
            "userAgent": ua_val,
            "details": details,
            "prevHash": row.prev_hash,
            "eventHash": row.event_hash,
        }

    @staticmethod
    def _row_to_dict(row: sqlite3.Row, actor_label: str) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "timestamp": row["timestamp"],
            "actorId": row["actor_id"],
            "actorEmail": actor_label,
            "actorRole": row["actor_role"],
            "category": row["category"],
            "action": row["action"],
            "targetType": row["target_type"],
            "targetId": row["target_id"],
            "outcome": row["result"].lower(),
            "result": row["result"],
            "correlationId": row["correlation_id"],
            "ipAddress": row["ip_sanitised"],
            "userAgent": row["user_agent_sanitised"],
            "details": json.loads(row["details_json"] or "{}"),
            "prevHash": row["prev_hash"],
            "eventHash": row["event_hash"],
        }

    def pseudonymise_actor(self, user_id: str) -> None:
        if not user_id:
            return
        digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:8]
        pseudo = f"Deleted User ({digest})"
        if self._use_postgres():
            with get_db() as session:
                cur = session.get(AuditActorLabel, user_id)
                if cur:
                    cur.display_label = pseudo
                    cur.pseudonymised = True
                else:
                    session.add(
                        AuditActorLabel(
                            actor_id=user_id,
                            display_label=pseudo,
                            pseudonymised=True,
                        )
                    )
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_actor_labels (actor_id, display_label, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(actor_id) DO UPDATE SET display_label = excluded.display_label, updated_at = excluded.updated_at
                """,
                (user_id, pseudo, now),
            )

    def _build_where(
        self,
        *,
        actor: Optional[str] = None,
        role: Optional[str] = None,
        category: Optional[str] = None,
        action: Optional[str] = None,
        result: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search: Optional[str] = None,
    ) -> tuple[str, List[Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if actor and actor.strip():
            a = f"%{actor.strip().lower()}%"
            clauses.append("(LOWER(e.actor_id) LIKE ? OR LOWER(COALESCE(l.display_label, '')) LIKE ?)")
            params.extend([a, a])
        if role and role.strip() and role.strip().lower() != "all":
            clauses.append("LOWER(e.actor_role) = ?")
            params.append(role.strip().lower())
        if category and category.strip() and category.strip().lower() != "all":
            clauses.append("LOWER(e.category) = ?")
            params.append(category.strip().lower())
        if action and action.strip() and action.strip().lower() != "all":
            clauses.append("LOWER(e.action) = ?")
            params.append(action.strip().lower())
        if result and result.strip() and result.strip().lower() != "all":
            clauses.append("UPPER(e.result) = ?")
            params.append(result.strip().upper())
        if date_from and date_from.strip():
            clauses.append("e.timestamp >= ?")
            params.append(date_from.strip())
        if date_to and date_to.strip():
            to_val = date_to.strip()
            if len(to_val) == 10:
                to_val = to_val + "T23:59:59.999999+00:00"
            clauses.append("e.timestamp <= ?")
            params.append(to_val)
        if search and search.strip():
            s = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(COALESCE(l.display_label, e.actor_id)) LIKE ? OR LOWER(e.action) LIKE ? "
                "OR LOWER(e.target_id) LIKE ? OR LOWER(e.category) LIKE ? OR LOWER(e.result) LIKE ?)"
            )
            params.extend([s, s, s, s, s])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, params

    def query_events(
        self,
        *,
        page: int = 1,
        page_size: int = 25,
        actor: Optional[str] = None,
        role: Optional[str] = None,
        category: Optional[str] = None,
        action: Optional[str] = None,
        result: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        safe_page = max(1, int(page))
        safe_size = min(100, max(1, int(page_size)))
        offset = (safe_page - 1) * safe_size

        if self._use_postgres():
            return self._query_events_pg(
                safe_page=safe_page,
                safe_size=safe_size,
                offset=offset,
                actor=actor,
                role=role,
                category=category,
                action=action,
                result=result,
                date_from=date_from,
                date_to=date_to,
                search=search,
            )

        where_sql, params = self._build_where(
            actor=actor,
            role=role,
            category=category,
            action=action,
            result=result,
            date_from=date_from,
            date_to=date_to,
            search=search,
        )

        with self._lock, self._connect() as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM audit_events e LEFT JOIN audit_actor_labels l ON e.actor_id = l.actor_id {where_sql}",
                    params,
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                f"""
                SELECT e.*, COALESCE(l.display_label, e.actor_id) AS actor_label
                FROM audit_events e
                LEFT JOIN audit_actor_labels l ON e.actor_id = l.actor_id
                {where_sql}
                ORDER BY e.seq DESC
                LIMIT ? OFFSET ?
                """,
                [*params, safe_size, offset],
            ).fetchall()

            now = time.time()
            summary_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_events,
                    SUM(CASE WHEN result = 'SUCCESS' THEN 1 ELSE 0 END) AS success_count,
                    SUM(CASE WHEN result = 'FAILURE' THEN 1 ELSE 0 END) AS failure_count,
                    SUM(CASE WHEN result = 'DENIED' THEN 1 ELSE 0 END) AS denied_count,
                    COUNT(DISTINCT CASE WHEN created_epoch >= ? AND actor_id != 'anonymous' THEN actor_id END) AS active_24h,
                    COUNT(DISTINCT CASE WHEN created_epoch >= ? AND actor_id != 'anonymous' THEN actor_id END) AS active_7d
                FROM audit_events
                """,
                (now - 86400, now - 7 * 86400),
            ).fetchone()

        items = [self._row_to_dict(r, r["actor_label"]) for r in rows]
        total_pages = max(1, (total + safe_size - 1) // safe_size)
        return {
            "logs": items,
            "total": total,
            "page": safe_page,
            "pageSize": safe_size,
            "totalPages": total_pages,
            "retentionDays": DEFAULT_AUDIT_RETENTION_DAYS,
            "summary": {
                "totalEvents": int(summary_row["total_events"] or 0),
                "successCount": int(summary_row["success_count"] or 0),
                "failureCount": int(summary_row["failure_count"] or 0),
                "deniedCount": int(summary_row["denied_count"] or 0),
                "activeActors24h": int(summary_row["active_24h"] or 0),
                "activeActors7d": int(summary_row["active_7d"] or 0),
            },
        }

    def _build_pg_filters(
        self,
        *,
        actor: Optional[str] = None,
        role: Optional[str] = None,
        category: Optional[str] = None,
        action: Optional[str] = None,
        result: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Any]:
        clauses: List[Any] = []
        if actor and actor.strip():
            a = f"%{actor.strip().lower()}%"
            clauses.append(
                or_(
                    func.lower(AuditEvent.actor_id).like(a),
                    func.lower(func.coalesce(AuditActorLabel.display_label, "")).like(a),
                )
            )
        if role and role.strip() and role.strip().lower() != "all":
            clauses.append(func.lower(AuditEvent.actor_role) == role.strip().lower())
        if category and category.strip() and category.strip().lower() != "all":
            clauses.append(
                func.lower(text("audit_events.metadata_json::jsonb ->> '_category'")) == category.strip().lower()
            )
        if action and action.strip() and action.strip().lower() != "all":
            clauses.append(func.lower(AuditEvent.action) == action.strip().lower())
        if result and result.strip() and result.strip().lower() != "all":
            clauses.append(func.upper(AuditEvent.outcome) == result.strip().upper())
        if date_from and date_from.strip():
            clauses.append(AuditEvent.timestamp >= date_from.strip())
        if date_to and date_to.strip():
            to_val = date_to.strip()
            if len(to_val) == 10:
                to_val = to_val + "T23:59:59.999999+00:00"
            clauses.append(AuditEvent.timestamp <= to_val)
        if search and search.strip():
            s = f"%{search.strip().lower()}%"
            clauses.append(
                or_(
                    func.lower(func.coalesce(AuditActorLabel.display_label, AuditEvent.actor_id)).like(s),
                    func.lower(AuditEvent.action).like(s),
                    func.lower(AuditEvent.target_id).like(s),
                    func.lower(AuditEvent.metadata_json).like(s),
                    func.lower(AuditEvent.outcome).like(s),
                )
            )
        return clauses

    def _query_events_pg(
        self,
        *,
        safe_page: int,
        safe_size: int,
        offset: int,
        actor: Optional[str] = None,
        role: Optional[str] = None,
        category: Optional[str] = None,
        action: Optional[str] = None,
        result: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        clauses = self._build_pg_filters(
            actor=actor,
            role=role,
            category=category,
            action=action,
            result=result,
            date_from=date_from,
            date_to=date_to,
            search=search,
        )
        with get_db() as session:
            count_stmt = (
                select(func.count())
                .select_from(AuditEvent)
                .outerjoin(AuditActorLabel, AuditEvent.actor_id == AuditActorLabel.actor_id)
            )
            if clauses:
                count_stmt = count_stmt.where(*clauses)
            total = int(session.execute(count_stmt).scalar_one())

            rows_stmt = (
                select(AuditEvent, func.coalesce(AuditActorLabel.display_label, AuditEvent.actor_id).label("actor_label"))
                .outerjoin(AuditActorLabel, AuditEvent.actor_id == AuditActorLabel.actor_id)
            )
            if clauses:
                rows_stmt = rows_stmt.where(*clauses)
            rows_stmt = rows_stmt.order_by(AuditEvent.seq.desc()).limit(safe_size).offset(offset)
            rows = session.execute(rows_stmt).all()

            now = time.time()
            summary_row = session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS total_events,
                        SUM(CASE WHEN outcome = 'SUCCESS' THEN 1 ELSE 0 END) AS success_count,
                        SUM(CASE WHEN outcome = 'FAILURE' THEN 1 ELSE 0 END) AS failure_count,
                        SUM(CASE WHEN outcome = 'DENIED' THEN 1 ELSE 0 END) AS denied_count,
                        COUNT(DISTINCT CASE WHEN created_epoch >= :c24 AND actor_id != 'anonymous' THEN actor_id END) AS active_24h,
                        COUNT(DISTINCT CASE WHEN created_epoch >= :c7d AND actor_id != 'anonymous' THEN actor_id END) AS active_7d
                    FROM audit_events
                    """
                ),
                {"c24": now - 86400, "c7d": now - 7 * 86400},
            ).mappings().one()

        items = [self._pg_row_to_dict(r[0], r[1]) for r in rows]
        total_pages = max(1, (total + safe_size - 1) // safe_size)
        return {
            "logs": items,
            "total": total,
            "page": safe_page,
            "pageSize": safe_size,
            "totalPages": total_pages,
            "retentionDays": DEFAULT_AUDIT_RETENTION_DAYS,
            "summary": {
                "totalEvents": int(summary_row["total_events"] or 0),
                "successCount": int(summary_row["success_count"] or 0),
                "failureCount": int(summary_row["failure_count"] or 0),
                "deniedCount": int(summary_row["denied_count"] or 0),
                "activeActors24h": int(summary_row["active_24h"] or 0),
                "activeActors7d": int(summary_row["active_7d"] or 0),
            },
        }

    def export_csv(self, **filters: Any) -> str:
        if self._use_postgres():
            clauses = self._build_pg_filters(**filters)
            with get_db() as session:
                stmt = (
                    select(AuditEvent, func.coalesce(AuditActorLabel.display_label, AuditEvent.actor_id).label("actor_label"))
                    .outerjoin(AuditActorLabel, AuditEvent.actor_id == AuditActorLabel.actor_id)
                )
                if clauses:
                    stmt = stmt.where(*clauses)
                rows = session.execute(stmt.order_by(AuditEvent.seq.desc()).limit(5000)).all()
            items = [self._pg_row_to_dict(r[0], r[1]) for r in rows]
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([
                "Event ID", "Timestamp (UTC)", "Actor ID", "Actor", "Role",
                "Category", "Action", "Target Type", "Target ID", "Result",
                "Correlation ID", "Sanitised IP", "Details", "Event Hash",
            ])
            for item in items:
                writer.writerow([
                    _csv_safe(item["id"]),
                    _csv_safe(item["timestamp"]),
                    _csv_safe(item["actorId"]),
                    _csv_safe(item["actorEmail"]),
                    _csv_safe(item["actorRole"]),
                    _csv_safe(item["category"]),
                    _csv_safe(item["action"]),
                    _csv_safe(item["targetType"]),
                    _csv_safe(item["targetId"]),
                    _csv_safe(item["result"]),
                    _csv_safe(item["correlationId"]),
                    _csv_safe(item["ipAddress"]),
                    _csv_safe(json.dumps(item["details"], sort_keys=True)),
                    _csv_safe(item["eventHash"]),
                ])
            return buf.getvalue()
        where_sql, params = self._build_where(**filters)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT e.*, COALESCE(l.display_label, e.actor_id) AS actor_label
                FROM audit_events e
                LEFT JOIN audit_actor_labels l ON e.actor_id = l.actor_id
                {where_sql}
                ORDER BY e.seq DESC
                LIMIT 5000
                """,
                params,
            ).fetchall()

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Event ID", "Timestamp (UTC)", "Actor ID", "Actor", "Role",
            "Category", "Action", "Target Type", "Target ID", "Result",
            "Correlation ID", "Sanitised IP", "Details", "Event Hash",
        ])
        for r in rows:
            writer.writerow([
                _csv_safe(r["id"]),
                _csv_safe(r["timestamp"]),
                _csv_safe(r["actor_id"]),
                _csv_safe(r["actor_label"]),
                _csv_safe(r["actor_role"]),
                _csv_safe(r["category"]),
                _csv_safe(r["action"]),
                _csv_safe(r["target_type"]),
                _csv_safe(r["target_id"]),
                _csv_safe(r["result"]),
                _csv_safe(r["correlation_id"]),
                _csv_safe(r["ip_sanitised"]),
                _csv_safe(r["details_json"]),
                _csv_safe(r["event_hash"]),
            ])
        return buf.getvalue()

    def purge_expired(self, retention_days: Optional[int] = None) -> int:
        days = max(1, int(retention_days if retention_days is not None else DEFAULT_AUDIT_RETENTION_DAYS))
        cutoff = time.time() - (days * 86400)
        if self._use_postgres():
            with get_db() as session:
                res = session.execute(delete(AuditEvent).where(AuditEvent.created_epoch < cutoff))
                return int(res.rowcount or 0)
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM audit_events WHERE created_epoch < ?", (cutoff,))
            return int(cur.rowcount or 0)

    def verify_chain(self, limit: int = 500) -> Dict[str, Any]:
        if self._use_postgres():
            with get_db() as session:
                res = PostgresRepository.verify_hash_chain(session, "AUDIT_EVENTS")
                if res["valid"]:
                    return {"valid": True, "checked": res["checked"]}
                broken_seq = res.get("brokenAtSeq")
                broken_id = None
                if broken_seq is not None:
                    broken_id = session.execute(
                        select(AuditEvent.id).where(AuditEvent.seq == broken_seq)
                    ).scalar_one_or_none()
                return {"valid": False, "checked": res["checked"], "brokenAtId": broken_id}
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY seq ASC LIMIT ?",
                (limit,),
            ).fetchall()
        expected_prev = "0" * 64
        for r in rows:
            if r["prev_hash"] != expected_prev:
                return {"valid": False, "checked": len(rows), "brokenAtId": r["id"]}
            payload = "|".join([
                r["timestamp"], r["actor_id"], r["actor_role"], r["category"], r["action"],
                r["target_type"], r["target_id"], r["result"], r["details_json"], r["prev_hash"],
            ])
            computed = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            if computed != r["event_hash"]:
                return {"valid": False, "checked": len(rows), "brokenAtId": r["id"]}
            expected_prev = r["event_hash"]
        return {"valid": True, "checked": len(rows)}
