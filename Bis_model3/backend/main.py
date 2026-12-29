import os
import base64
import ipaddress

import re
import uuid
import asyncio
import json
import logging
import mimetypes
import sqlite3
import time
import hashlib
import hmac
import secrets
import smtplib
from email.message import EmailMessage
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Dict, Any, Tuple
from urllib.parse import quote, urlsplit
from dotenv import load_dotenv

# Load environment variables from backend/.env and project root .env
load_dotenv()
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", ".env"))

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query, WebSocket, WebSocketDisconnect, Header, Depends, Request, Response
from fastapi.responses import FileResponse, StreamingResponse, PlainTextResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, ConfigDict, Field
from rag_engine import rag_engine, detect_bis_standard, conversational_assistant, conversation_store
from document_intelligence import (
    run_document_intelligence_pipeline,
    check_cross_document_consistency,
)
from email_templates import build_otp_email_content
from cache import app_cache
from audit_store import AuditTrailStore
from audit_service import CentralAuditService
from admin_operations import (
    CANONICAL_ROLES,
    CRITICAL_PERSISTENCE_ERROR_CODE,
    CRITICAL_PERSISTENCE_ERROR_MESSAGE,
    DEFAULT_BIS_SCHEMES,
    PERMISSION_DESCRIPTIONS,
    ROLE_PERMISSIONS,
    critical_persistence_error,
    deliver_security_alert_notification,
    has_permission,
    normalize_role,
    recover_pending_notifications,
    require_permission,
)
from sqlalchemy import text as sa_text, update as sa_update
from db.database import (
    check_db_health,
    get_database_url,
    get_db,
    get_rls_db,
    init_db_engine,
    validate_database_config,
)
from notification_orchestrator import (
    classify_event_priority,
    enqueue_multichannel_deliveries_tx,
    evaluate_channel_eligibility,
    get_channel_capabilities,
    normalize_notification_preferences,
    process_pending_deliveries,
    schedule_delivery_drain,
)
from db.models import AccountSecurity, LoginChallenge, PasskeyCredential, PasswordResetToken, TrustedDevice, User as PgUser, UserSession as PgUserSession, WebAuthnChallenge
from account_security import (consume_recovery_code, decrypt_totp_secret, encrypt_totp_secret, generate_recovery_codes, generate_totp_secret, hash_recovery_code, totp_uri, verify_totp)
from db.repository import PostgresRepository
from rag.product_questionnaire import build_questionnaire
from whatsapp_flow_endpoint import process_encrypted_request
from whatsapp_service import (
    WhatsAppConfig,
    verify_webhook_signature,
    durable_message_store,
    whatsapp_client,
    format_whatsapp_message,
)
from whatsapp_questionnaire import product_questionnaire as whatsapp_product_questionnaire
from whatsapp_linking import (
    WhatsAppLinkStore,
    WhatsAppLinkingError,
    normalize_e164_phone,
)
from registration_store import (
    OTP_TTL_SECONDS,
    RegistrationStore,
    RegistrationError,
    normalize_email,
    verify_registration_token,
)
whatsapp_link_store = WhatsAppLinkStore()
registration_store = RegistrationStore()
registration_store.recover_interrupted_activations()
from security import (
    hash_password, verify_password, is_legacy_password_hash,
    create_access_token, decode_access_token, get_jwt_secret,
)

def sanitize_user(user_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Strip sensitive fields like password hashes and OTP hashes before client transmission."""
    safe = dict(user_dict)
    safe.pop("passwordHash", None)
    safe.pop("password", None)
    safe.pop("pendingEmailChallenge", None)
    role_key = str(safe.get("role") or "").strip().lower().replace(" ", "_")
    if role_key in {"super_admin", "super_administrator"}:
        safe["role"] = "super_admin"
        safe["userType"] = "Super Administrator"
    elif role_key in {"security_admin", "security_administrator"}:
        safe["role"] = "security_admin"
        safe["userType"] = "Security Administrator"
    elif role_key == "admin":
        safe["role"] = "admin"
        safe["userType"] = "Admin"
    return safe


# Production structured logging
import contextvars

_correlation_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")


class _CorrelationLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = _correlation_id_ctx.get("-")
        return True


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("isense_backend")
logger.addFilter(_CorrelationLogFilter())

is_production_environment = (
    os.getenv("APP_ENV", "development").strip().lower() == "production"
)

app = FastAPI(
    title="ISense BIS Certification Assistance API",
    description="Production-grade real-time RAG-grounded backend serving WhatsApp & Web portals for Bureau of Indian Standards compliance.",
    version="1.2.0",
    docs_url=None if is_production_environment else "/docs",
    redoc_url=None if is_production_environment else "/redoc",
    openapi_url=None if is_production_environment else "/openapi.json",
)


class CriticalPersistenceError(RuntimeError):
    """Raised when required database persistence fails and silent JSON fallback is refused."""


@app.exception_handler(CriticalPersistenceError)
async def _critical_persistence_exception_handler(request: Request, exc: CriticalPersistenceError):
    return JSONResponse(
        status_code=503,
        content={
            "detail": {
                "code": CRITICAL_PERSISTENCE_ERROR_CODE,
                "message": CRITICAL_PERSISTENCE_ERROR_MESSAGE,
            }
        },
    )

# Stage 2.15: Bounded rolling API latency & correlation diagnostics
import asyncio
from collections import deque

_perf_lock = threading.Lock() if "threading" in globals() else None
_route_latencies: Dict[str, deque] = {}
_route_errors: Dict[str, int] = {}


def _record_route_metric(route_key: str, duration_ms: float, status_code: int) -> None:
    global _perf_lock
    if _perf_lock is None:
        import threading as _th
        _perf_lock = _th.Lock()
    with _perf_lock:
        if route_key not in _route_latencies and len(_route_latencies) >= 300:
            route_key = "OVERFLOW"
        buf = _route_latencies.setdefault(route_key, deque(maxlen=200))
        buf.append(duration_ms)
        if status_code >= 500:
            _route_errors[route_key] = _route_errors.get(route_key, 0) + 1


def _get_performance_metrics_snapshot() -> Dict[str, Any]:
    if _perf_lock is None:
        return {"routes": {}}
    with _perf_lock:
        summary: Dict[str, Any] = {}
        for rk, buf in _route_latencies.items():
            samples = sorted(buf)
            if not samples:
                continue
            p95_idx = min(len(samples) - 1, max(0, int(len(samples) * 0.95) - 1))
            summary[rk] = {
                "count": len(samples),
                "avgMs": round(sum(samples) / len(samples), 2),
                "p95Ms": round(samples[p95_idx], 2),
                "maxMs": round(samples[-1], 2),
                "errors5xx": _route_errors.get(rk, 0),
            }
        return {"routes": summary}


# Gzip compression for production speed
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def request_diagnostics_middleware(request: Request, call_next):
    corr_id = (request.headers.get("x-correlation-id") or request.headers.get("x-request-id") or f"req-{uuid.uuid4().hex[:12]}").strip()
    request.state.correlation_id = corr_id
    ctx_tok = _correlation_id_ctx.set(corr_id)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        _correlation_id_ctx.reset(ctx_tok)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    matched_route = request.scope.get("route")
    route_tpl = getattr(matched_route, "path", None) if matched_route else None
    route_key = f"{request.method} {route_tpl or 'UNMATCHED'}"
    _record_route_metric(route_key, elapsed_ms, response.status_code)
    response.headers["X-Correlation-ID"] = corr_id
    response.headers["X-Response-Time-Ms"] = str(elapsed_ms)
    return response

# Restrict browser access to the configured frontend origin.
frontend_url = os.getenv("FRONTEND_URL", "").strip()
frontend_origin = ""

if frontend_url:
    parsed_frontend_url = urlsplit(frontend_url)
    if parsed_frontend_url.scheme in ("http", "https") and parsed_frontend_url.netloc:
        frontend_origin = f"{parsed_frontend_url.scheme}://{parsed_frontend_url.netloc}"

if is_production_environment and not frontend_origin:
    raise RuntimeError("FRONTEND_URL must be configured for production CORS.")

allowed_origins = (
    [frontend_origin]
    if is_production_environment
    else ["http://localhost:5173", "http://127.0.0.1:5173"]
)

if frontend_origin and frontend_origin not in allowed_origins:
    allowed_origins.append(frontend_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
)

# Local persistence directory
STORAGE_DIR = os.path.abspath(
    os.getenv(
        "ISENSE_STORAGE_DIR",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "storage")
    )
)
os.makedirs(STORAGE_DIR, exist_ok=True)

# Production defaults to the existing database. Tests can override this path.
STORAGE_FILE = os.path.abspath(
    os.getenv("ISENSE_STORAGE_FILE", os.path.join(STORAGE_DIR, "isense_db.json"))
)
os.makedirs(os.path.dirname(STORAGE_FILE), exist_ok=True)

# Real-time event broadcaster for connected clients
class RealtimeBroadcaster:
    def __init__(self):
        self.active_websockets: Dict[WebSocket, str] = {}
        self.sse_queues: Dict[asyncio.Queue, str] = {}

    async def connect_ws(self, websocket: WebSocket, user_id: str):
        self.active_websockets[websocket] = user_id
        logger.info("Authenticated WebSocket connected for user %s", user_id)

    def disconnect_ws(self, websocket: WebSocket):
        self.active_websockets.pop(websocket, None)

    def connect_sse(self, user_id: str) -> asyncio.Queue:
        queue = asyncio.Queue()
        self.sse_queues[queue] = user_id
        return queue

    def disconnect_sse(self, queue: asyncio.Queue):
        self.sse_queues.pop(queue, None)

    def _get_event_owner(self, data: Dict[str, Any]) -> Optional[str]:
        application = data.get("application")
        document = data.get("document")

        if isinstance(application, dict) and application.get("userId"):
            return application["userId"]

        if isinstance(document, dict):
            application_id = document.get("applicationId")
            if application_id:
                target = next(
                    (app for app in applications_db
                     if app.get("id") == application_id),
                    None
                )
                return target.get("userId") if target else None

        user_id = data.get("userId")
        if user_id:
            return user_id

        application_id = data.get("applicationId")
        if application_id:
            target = next(
                (app for app in applications_db
                 if app.get("id") == application_id),
                None
            )
            return target.get("userId") if target else None

        return None

    async def broadcast(self, event_type: str, data: Dict[str, Any]):
        if event_type in {"user_registered", "whatsapp_inquiry"}:
            return

        owner_id = self._get_event_owner(data)

        # Fail closed: never send events without a verified owner.
        if not owner_id:
            logger.warning("Skipping unowned real-time event: %s", event_type)
            return

        payload = {
            "type": event_type,
            "data": data,
            "timestamp": datetime.now().isoformat()
        }
        json_str = json.dumps(payload)

        for websocket, user_id in list(self.active_websockets.items()):
            if user_id != owner_id:
                continue
            try:
                await websocket.send_text(json_str)
            except Exception:
                self.disconnect_ws(websocket)
        for queue, user_id in list(self.sse_queues.items()):
            if user_id == owner_id:
                await queue.put(json_str)
broadcaster = RealtimeBroadcaster()

# In-memory user notification store used ONLY when DATABASE_URL is not configured (unit tests without PG)
_in_memory_user_notifications: List[Dict[str, Any]] = []


def _emit_user_notification(
    *,
    recipient_user_id: Optional[str],
    event_type: str,
    title: str,
    message: str,
    link_url: str,
    idempotency_key: str,
    application_id: Optional[str] = None,
    document_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Create an idempotent in-app user notification and enqueue multi-channel deliveries.
    Never raises so a notification failure cannot invalidate a committed business operation.
    """
    if not recipient_user_id or recipient_user_id not in users_db:
        return None
    user_obj = users_db.get(recipient_user_id) or {}
    priority = classify_event_priority(event_type)
    wa_state: Dict[str, Any] = {}
    try:
        wa_store = globals().get("whatsapp_link_store")
        if wa_store is not None:
            wa_state = wa_store.get_user_status(recipient_user_id) or {}
    except Exception:
        wa_state = {}

    eligibility = evaluate_channel_eligibility(
        user=user_obj,
        wa_link=wa_state,
        event_type=event_type,
        priority=priority,
        has_active_push_subs=False,
    )

    try:
        if get_database_url():
            with get_db() as pg_session:
                notif, _ = PostgresRepository.create_user_notification_tx(
                    pg_session,
                    recipient_user_id=recipient_user_id,
                    event_type=event_type,
                    title=title,
                    message=message,
                    link_url=link_url,
                    idempotency_key=idempotency_key,
                    application_id=application_id,
                    document_id=document_id,
                )
                base_url = os.getenv("FRONTEND_BASE_URL", "http://localhost:8080").strip() or "http://localhost:8080"
                enqueue_multichannel_deliveries_tx(
                    pg_session,
                    user=user_obj,
                    wa_link=wa_state,
                    notification_id=notif.get("id"),
                    event_id=idempotency_key,
                    event_type=event_type,
                    title=title,
                    message=message,
                    link_url=link_url,
                    application_id=application_id,
                    base_url=base_url,
                )
                notif["priority"] = priority
                notif["desktopEligible"] = bool(eligibility.get("desktop_foreground", False))
            email_fn = globals().get("send_transactional_email")
            if callable(email_fn):
                schedule_delivery_drain(email_fn)
            return notif
        for existing in _in_memory_user_notifications:
            if existing.get("idempotencyKey") == idempotency_key:
                return existing
        notif = {
            "id": f"un-{uuid.uuid4().hex[:12]}",
            "recipientUserId": recipient_user_id,
            "eventType": event_type,
            "title": title,
            "message": message,
            "linkUrl": link_url,
            "applicationId": application_id,
            "documentId": document_id,
            "idempotencyKey": idempotency_key,
            "priority": priority,
            "desktopEligible": bool(eligibility.get("desktop_foreground", False)),
            "isRead": False,
            "readAt": None,
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        _in_memory_user_notifications.insert(0, notif)
        return notif
    except Exception:
        logger.exception("Failed to create user notification for %s (%s)", recipient_user_id, event_type)
        return None

# Seed data
DEFAULT_USERS = {
    "usr-9021": {
        "id": "usr-9021",
        "fullName": "Rajesh Sharma",
        "email": "rajesh.sharma@lumensystems.in",
        "passwordHash": hash_password("Password@123"),
        "phone": "+91 98765 43210",
        "userType": "Manufacturer",
        "organisation": "Lumen Systems Private Limited",
        "createdAt": "2025-01-15T09:30:00Z"
    },
    "usr-9022": {
        "id": "usr-9022",
        "fullName": "Priya Patel",
        "email": "priya.patel@solartekindia.com",
        "passwordHash": hash_password("Password@123"),
        "phone": "+91 98123 45678",
        "userType": "Manufacturer",
        "organisation": "SolarTek Energy India",
        "createdAt": "2025-02-01T10:00:00Z"
    }
}

DEFAULT_APPLICATIONS = [
    {
        "id": "APP-001",
        "userId": "usr-9021",
        "productName": "LED Bulb (9W - 12W)",
        "productCategory": "Electronics & Lighting",
        "manufacturer": "Lumen Systems Pvt Ltd",
        "countryOfOrigin": "India",
        "description": "Self-ballasted LED lamps intended for general domestic and commercial lighting fixtures.",
        "applicantName": "Rajesh Sharma",
        "applicantEmail": "rajesh.sharma@lumensystems.in",
        "status": "In Progress",
        "progress": 72,
        "currentStage": "Document Review & Verification",
        "standardCode": "IS 16102 (Part 1)",
        "standardTitle": "Self-Ballasted LED-Lamps for General Lighting Services - Part 1: Safety Requirements",
        "totalDocuments": 9,
        "completedDocuments": 7,
        "createdAt": "2025-02-10T10:15:00Z",
        "updatedAt": "2025-02-28T14:20:00Z",
        "requirementsCount": {"total": 9, "completed": 7}
    },
    {
        "id": "APP-002",
        "userId": "usr-9021",
        "productName": "Smart Wi-Fi Plug (16A)",
        "productCategory": "Smart Devices & IoT",
        "manufacturer": "Lumen Systems Pvt Ltd",
        "countryOfOrigin": "India",
        "description": "IoT-enabled wireless smart plug with surge protection and remote app control.",
        "applicantName": "Rajesh Sharma",
        "applicantEmail": "rajesh.sharma@lumensystems.in",
        "status": "Documents Pending",
        "progress": 45,
        "currentStage": "Requirement Checklist & Documentation",
        "standardCode": "IS 13252 (Part 1) / IS 1293",
        "standardTitle": "Information Technology Equipment & Plugs/Sockets Safety Requirements",
        "totalDocuments": 8,
        "completedDocuments": 4,
        "createdAt": "2025-02-18T11:00:00Z",
        "updatedAt": "2025-03-01T09:45:00Z",
        "requirementsCount": {"total": 8, "completed": 4}
    },
    {
        "id": "APP-003",
        "userId": "usr-9021",
        "productName": "Electric Ceiling Fan (1200mm)",
        "productCategory": "Household Electrical Appliances",
        "manufacturer": "Lumen Airflow Division",
        "countryOfOrigin": "India",
        "description": "Energy-efficient brushless DC (BLDC) ceiling fan with remote regulator.",
        "applicantName": "Rajesh Sharma",
        "applicantEmail": "rajesh.sharma@lumensystems.in",
        "status": "Completed",
        "progress": 100,
        "currentStage": "Ready for Official Submission",
        "standardCode": "IS 374: 2019",
        "standardTitle": "Electric Ceiling Type Fans and Regulators - Specification",
        "totalDocuments": 10,
        "completedDocuments": 10,
        "createdAt": "2025-01-05T08:00:00Z",
        "updatedAt": "2025-02-15T16:30:00Z",
        "requirementsCount": {"total": 10, "completed": 10}
    },
    {
        "id": "APP-004",
        "userId": "usr-9022",
        "productName": "Commercial Solar Inverter 20kW",
        "productCategory": "Electronics & IT Products",
        "manufacturer": "SolarTek Energy India",
        "countryOfOrigin": "India",
        "description": "Grid-connected 3-phase photovoltaic solar inverter with islanding protection and MPPT tracking.",
        "applicantName": "Priya Patel",
        "applicantEmail": "priya.patel@solartekindia.com",
        "status": "In Progress",
        "progress": 35,
        "currentStage": "Requirements & Document Compilation",
        "standardCode": "IS 16221 (Part 2) : 2015 / IS 16169 : 2014",
        "standardTitle": "Safety of Power Converters for Use in Photovoltaic Power Systems & Anti-Islanding",
        "totalDocuments": 8,
        "completedDocuments": 2,
        "createdAt": "2025-02-20T11:30:00Z",
        "updatedAt": "2025-03-02T16:00:00Z",
        "requirementsCount": {"total": 8, "completed": 2}
    }
]

DEFAULT_REQUIREMENTS = {
    "APP-001": [
        {
            "id": "req-1",
            "applicationId": "APP-001",
            "title": "Product Details & Technical Specifications",
            "description": "Complete technical datasheets, operating wattage, voltage ranges, and luminaire casing materials.",
            "status": "completed",
            "source": "Configured BIS Knowledge Base — Technical Schedule Annex A",
            "actionLabel": "View Details",
            "sectionRef": "Section 3.1"
        },
        {
            "id": "req-2",
            "applicationId": "APP-001",
            "title": "Manufacturer & Factory Registration Details",
            "description": "Factory license, DIC / Udyam registration, and layout plan of manufacturing premises.",
            "status": "completed",
            "source": "Configured BIS Knowledge Base — General Registration Guidelines",
            "actionLabel": "View Details",
            "sectionRef": "Section 2.4"
        },
        {
            "id": "req-7",
            "applicationId": "APP-001",
            "title": "Safety Test Documentation from Recognized Lab",
            "description": "Complete safety and endurance test report according to IS 16102 (Part 1).",
            "status": "completed",
            "source": "Configured BIS Knowledge Base — Safety Protocol 16102",
            "actionLabel": "View Test Report",
            "sectionRef": "Clause 8.0 - 15.0"
        },
        {
            "id": "req-8",
            "applicationId": "APP-001",
            "title": "Factory Quality Assurance & Competency Plan",
            "description": "Documented internal quality control plan and qualifications of QC personnel.",
            "status": "pending",
            "source": "Configured BIS Knowledge Base — Quality Control Schema",
            "actionLabel": "Upload QAP Document",
            "sectionRef": "Clause 5.2"
        },
        {
            "id": "req-9",
            "applicationId": "APP-001",
            "title": "Brand / Trademark Authorization Verification",
            "description": "Registered trademark deed or authorization letter from brand owner for use on product and packaging.",
            "status": "pending",
            "source": "Configured BIS Knowledge Base — Brand Ownership Guidelines",
            "actionLabel": "Provide Authorization",
            "sectionRef": "Section 4.1"
        }
    ]
}

DEFAULT_DOCUMENTS = [
    {
        "id": "doc-101",
        "applicationId": "APP-001",
        "name": "Product Technical Specification Sheet",
        "category": "Product Specification",
        "status": "Uploaded",
        "uploadedAt": "2025-02-11T14:32:00Z",
        "fileName": "LED_9W_Specification_Rev2.pdf",
        "fileSize": "2.4 MB",
        "fileType": "application/pdf",
        "verificationNote": "Document information check: All technical parameters match application scope.",
        "isRequired": True
    },
    {
        "id": "doc-102",
        "applicationId": "APP-001",
        "name": "Safety Test Report (IS 16102)",
        "category": "Test Report",
        "status": "Under Validation",
        "uploadedAt": "2025-02-25T16:15:00Z",
        "fileName": "NABL_TestReport_TR-88192.pdf",
        "fileSize": "5.8 MB",
        "fileType": "application/pdf",
        "verificationNote": "Under review: AI consistency check in progress against safety parameter clauses.",
        "isRequired": True
    },
    {
        "id": "doc-104",
        "applicationId": "APP-001",
        "name": "Manufacturing Premise Address Proof",
        "category": "Address Proof",
        "status": "Missing",
        "uploadedAt": None,
        "isRequired": True,
        "verificationNote": "Pending: Utility bill or premises lease agreement required within last 3 months."
    }
]

DEFAULT_ACTIVITIES = [
    {
        "id": "act-1",
        "applicationId": "APP-001",
        "title": "Safety Test Report uploaded",
        "description": "NABL lab report TR-88192 submitted for technical parameter analysis.",
        "timestamp": "Just now",
        "type": "document_upload",
        "actor": "Rajesh Sharma"
    },
    {
        "id": "act-2",
        "applicationId": "APP-001",
        "title": "Document Information Check complete",
        "description": "Manufacturer Registration Certificate verified against application records.",
        "timestamp": "Yesterday at 4:15 PM",
        "type": "status_change",
        "actor": "ISense Engine"
    }
]

# Load from PostgreSQL when DATABASE_URL is configured; otherwise load from disk
def load_state():
    require_db = os.getenv("DB_REQUIRE_DATABASE_URL", "").strip().lower() == "true"
    if get_database_url() or require_db:
        validate_database_config(require_url=require_db)
        init_db_engine()
        with get_db() as pg_session:
            return PostgresRepository.load_runtime_state(
                pg_session,
                default_users=DEFAULT_USERS,
                default_applications=DEFAULT_APPLICATIONS,
                default_requirements=DEFAULT_REQUIREMENTS,
                default_documents=DEFAULT_DOCUMENTS,
                default_activities=DEFAULT_ACTIVITIES,
                default_schemes=DEFAULT_BIS_SCHEMES,
            )
    if os.path.exists(STORAGE_FILE):
        try:
            with open(STORAGE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                u_db = data.get("users", DEFAULT_USERS)
# Ensure default seeded users exist
                for d_id, d_user in DEFAULT_USERS.items():
                    if d_id not in u_db:
                        u_db[d_id] = d_user
                s_db = data.get("sessions", {})
                loaded_schemes = data.get("regulatorySchemes")
                if not isinstance(loaded_schemes, list) or not loaded_schemes:
                    merged_schemes = [dict(s) for s in DEFAULT_BIS_SCHEMES]
                else:
                    by_id = {s.get("id"): dict(s) for s in loaded_schemes if isinstance(s, dict) and s.get("id")}
                    merged_schemes = []
                    for d_s in DEFAULT_BIS_SCHEMES:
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
                return (
                    u_db,
                    data.get("applications", DEFAULT_APPLICATIONS),
                    data.get("requirements", DEFAULT_REQUIREMENTS),
                    data.get("documents", DEFAULT_DOCUMENTS),
                    data.get("activities", DEFAULT_ACTIVITIES),
                    s_db,
                    data.get("applicationRevisions", {}),
                    data.get("aiResearchHistory", {}),
                    data.get("auditLogs", []),
                    data.get("reviewerAssignments", []),
                    merged_schemes,
                )
        except Exception as e:
            logger.warning(f"Could not load state from disk: {e}. Using defaults.")
    return DEFAULT_USERS, DEFAULT_APPLICATIONS, DEFAULT_REQUIREMENTS, DEFAULT_DOCUMENTS, DEFAULT_ACTIVITIES, {}, {}, {}, [], [], list(DEFAULT_BIS_SCHEMES)

users_db, applications_db, requirements_db, documents_db, activities_db, sessions_db, application_revisions_db, ai_research_history_db, audit_logs_db, reviewer_assignments_db, regulatory_schemes_db = load_state()

import threading

state_lock = threading.RLock()
_api_error_stats: Dict[str, int] = {"total4xx": 0, "total5xx": 0}
audit_store = AuditTrailStore(db_path=os.path.join(STORAGE_DIR, "audit_trail.sqlite3"))
central_audit_service = CentralAuditService(db_path=audit_store.db_path)

_SECURITY_ACTIONS = {
    "login", "login_success", "login_failed", "logout", "otp_verified", "otp_failed",
    "otp_lockout", "password_reset_requested", "password_changed", "session_revoked",
    "other_sessions_revoked", "account_deleted", "access_denied", "cross_tenant_attempt",
    "rate_limit_triggered", "admin_role_changed", "role_changed", "user_suspended",
    "user_reactivated", "audit_integrity_failure", "audit_logs_exported",
}

_CRITICAL_AUDIT_ACTIONS = {
    "password_changed", "password_reset", "admin_role_changed", "role_changed",
    "user_suspended", "user_reactivated", "account_deleted", "document_deleted",
    "document_verified", "document_rejected", "other_sessions_revoked",
    "reviewer_assigned", "reviewer_reassigned", "reviewer_assignment_removed",
    "regulatory_source_created", "regulatory_source_updated", "regulatory_scheme_updated",
    "security_alert_resolved", "security_alert_assigned", "security_alert_acknowledged",
    "security_alert_reopened", "security_alert_noted", "application_re_evaluated",
}


def _infer_audit_category(action: str, target_type: str) -> str:
    act = (action or "").lower()
    tt = (target_type or "").lower()
    if act.startswith(("login", "logout", "password_", "suspicious_", "new_ip_", "new_device_", "trusted_device_", "totp_", "passkey_", "account_")) or tt == "session":
        return "auth"
    if act.startswith(("document_", "reviewer_")) or tt == "document":
        return "reviewer" if any(k in act for k in ("verified", "rejected", "resubmission", "reviewed")) else "document"
    if act.startswith(("application_", "requirements_", "bis_")) or tt in {"application", "requirement"}:
        return "application"
    if tt == "privacy" or "consent" in act:
        return "privacy"
    return "admin"


def _record_audit_log(
    *,
    actor: Optional[Dict[str, Any]],
    action: str,
    target_type: str,
    target_id: str,
    outcome: str = "success",
    category: Optional[str] = None,
    request: Optional[Request] = None,
    details: Optional[Dict[str, Any]] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    actor_id = actor.get("id") if isinstance(actor, dict) and actor.get("id") else "anonymous"
    actor_label = (actor.get("email") or actor_id) if isinstance(actor, dict) else "anonymous"
    actor_role = (
        (actor.get("role") or actor.get("userType") or "unknown")
        if isinstance(actor, dict)
        else "anonymous"
    )
    cat = category or _infer_audit_category(action, target_type)
    corr_id = (
        getattr(getattr(request, "state", None), "correlation_id", None)
        or (request.headers.get("x-request-id") if request else None)
    )
    client_ip = _get_client_ip(request) if request else (details or {}).get("ip")
    user_agent = request.headers.get("user-agent") if request else None
    is_critical = (action or "").lower() in _CRITICAL_AUDIT_ACTIONS

    try:
        entry = audit_store.record_event(
            actor_id=str(actor_id),
            actor_label=str(actor_label),
            actor_role=str(actor_role),
            category=cat,
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            result=outcome.upper(),
            correlation_id=corr_id,
            ip_address=client_ip,
            user_agent=user_agent,
            details=details,
            idempotency_key=idempotency_key,
        )
        if action != "audit_logs_viewed":
            act_lower = (action or "").lower()
            is_sec = act_lower in _SECURITY_ACTIONS or cat == "auth" or outcome.upper() in {"DENIED", "BLOCKED"}
            sev = (
                "CRITICAL" if "integrity_failure" in act_lower
                else "HIGH" if outcome.upper() in {"DENIED", "BLOCKED"} or act_lower in {"account_deleted", "admin_role_changed", "cross_tenant_attempt"}
                else "MEDIUM" if outcome.upper() == "FAILURE" or act_lower in {"password_changed", "other_sessions_revoked"}
                else "INFO"
            )
            app_ref = (details or {}).get("applicationId") or (str(target_id) if target_type == "application" else None)
            doc_ref = (details or {}).get("documentId") or (str(target_id) if target_type == "document" else None)
            central_audit_service.record_event(
                event_type=action,
                event_category="SECURITY" if is_sec else "BUSINESS",
                actor_id=str(actor_id),
                actor_role=str(actor_role),
                target_type=target_type,
                target_id=str(target_id),
                application_id=app_ref,
                document_id=doc_ref,
                action=action,
                outcome=outcome.upper(),
                severity=sev,
                source="ADMIN" if str(actor_role).lower() == "admin" else "WEB",
                correlation_id=entry.get("correlationId") or corr_id,
                ip_address=client_ip,
                user_agent=user_agent,
                change_summary=f"{action} on {target_type} {target_id}",
                metadata=details,
            )
    except Exception as exc:
        logger.error("Audit log persistence failed for action '%s' (%s)", action, type(exc).__name__)
        if is_critical:
            raise critical_persistence_error()
        return {
            "id": "audit-degraded",
            "correlationId": corr_id or "",
            "action": action,
            "result": "AUDIT_DEGRADED",
        }
    with state_lock:
        audit_logs_db.append(entry)
        if len(audit_logs_db) > 500:
            del audit_logs_db[:-500]
    return entry


def _persist_state_to_postgres_locked():
    pg_status = check_db_health()
    if not pg_status.get("connected"):
        raise CriticalPersistenceError("PostgreSQL database is unavailable; refusing fallback write.")
    try:
        with get_db() as pg_session:
            PostgresRepository.sync_runtime_state_tx(
                pg_session,
                users_db=users_db,
                applications_db=applications_db,
                requirements_db=requirements_db,
                documents_db=documents_db,
                activities_db=activities_db,
                sessions_db=sessions_db,
                application_revisions_db=application_revisions_db,
                ai_research_history_db=ai_research_history_db,
                reviewer_assignments_db=reviewer_assignments_db,
                regulatory_schemes_db=regulatory_schemes_db,
            )
    except CriticalPersistenceError:
        raise
    except Exception as exc:
        logger.exception("PostgreSQL state persistence failed: %s", type(exc).__name__)
        raise CriticalPersistenceError("PostgreSQL database persistence failed.") from exc


def save_state():
    if get_database_url():
        with state_lock:
            _persist_state_to_postgres_locked()
        return
    with state_lock:
        try:
            with open(STORAGE_FILE, "w", encoding="utf-8") as f:
                json.dump({
                    "users": users_db,
                    "applications": applications_db,
                    "requirements": requirements_db,
                    "documents": documents_db,
                    "activities": activities_db,
                    "sessions": sessions_db,
                    "applicationRevisions": application_revisions_db,
                    "aiResearchHistory": ai_research_history_db,
                    "auditLogs": audit_logs_db[-2000:],
                    "reviewerAssignments": reviewer_assignments_db,
                    "regulatorySchemes": regulatory_schemes_db,
                }, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving database state: {e}")


def save_state_strict():
    """Atomically persist application state under process-wide lock or raise an error."""
    if get_database_url():
        with state_lock:
            _persist_state_to_postgres_locked()
        return
    with state_lock:
        state = {
            "users": users_db,
            "applications": applications_db,
            "requirements": requirements_db,
            "documents": documents_db,
            "activities": activities_db,
            "sessions": sessions_db,
            "applicationRevisions": application_revisions_db,
            "aiResearchHistory": ai_research_history_db,
            "auditLogs": audit_logs_db[-2000:],
            "reviewerAssignments": reviewer_assignments_db,
            "regulatorySchemes": regulatory_schemes_db,
        }

        temp_file = STORAGE_FILE + ".state.tmp"
        try:
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
                f.flush()
                os.fsync(f.fileno())

            os.replace(temp_file, STORAGE_FILE)

        finally:
            if os.path.exists(temp_file):
                os.remove(temp_file)

# Password-reset tokens are stored separately from user records.
RESET_TOKENS_FILE = os.path.join(STORAGE_DIR, "password_reset_tokens.json")


def load_reset_tokens() -> Dict[str, Dict[str, Any]]:
    if get_database_url():
        return {}
    try:
        with open(RESET_TOKENS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        logger.exception("Could not load password-reset token store.")
        return {}


def save_reset_tokens(tokens: Dict[str, Dict[str, Any]]) -> None:
    if get_database_url():
        return
    temp_file = RESET_TOKENS_FILE + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(tokens, f)
    os.replace(temp_file, RESET_TOKENS_FILE)


password_reset_tokens = load_reset_tokens()


def send_transactional_email(
    recipient: str,
    subject: str,
    body: str,
    html_body: Optional[str] = None,
) -> None:
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587"))
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM_EMAIL", "").strip()
    sender_name = os.getenv("SMTP_FROM_NAME", "ISense Support").strip()

    if not all((host, username, password, sender)):
        raise RuntimeError("SMTP configuration is incomplete.")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = f"{sender_name} <{sender}>"
    message["To"] = recipient
    message.set_content(body)
    if html_body:
        message.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(host, port, timeout=15) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        smtp.login(username, password)
        smtp.send_message(message)


def send_password_reset_email(recipient: str, reset_url: str) -> None:
    import html as _html
    safe_url = _html.escape(reset_url, quote=True)
    plain_body = (
        "We received a request to reset your ISense password.\n\n"
        f"Use this link within 15 minutes:\n{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email."
    )
    html_body = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8" /><meta name="viewport" content="width=device-width, initial-scale=1.0" /></head>
<body style="margin:0;padding:0;background-color:#ffffff;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#ffffff;">
    <tr><td align="center" style="padding:36px 16px;">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:500px;background-color:#ffffff;">
        <tr><td style="padding:0 0 28px 0;">
          <table role="presentation" cellspacing="0" cellpadding="0" border="0"><tr>
            <td style="width:36px;height:36px;background-color:#1d4ed8;border-radius:8px;text-align:center;vertical-align:middle;color:#ffffff;font-size:15px;font-weight:700;">IS</td>
            <td style="padding-left:10px;font-size:20px;font-weight:700;color:#111827;vertical-align:middle;">ISense</td>
          </tr></table>
        </td></tr>
        <tr><td style="padding:0 0 12px 0;"><h1 style="margin:0;font-size:24px;line-height:32px;font-weight:700;color:#111827;">Reset your ISense password</h1></td></tr>
        <tr><td style="padding:0 0 22px 0;"><p style="margin:0;font-size:15px;line-height:23px;color:#4b5563;">We received a request to reset your ISense password. Use the button below within <strong>15 minutes</strong>.</p></td></tr>
        <tr><td style="padding:0 0 24px 0;">
          <a href="{safe_url}" style="display:inline-block;padding:12px 24px;background-color:#1d4ed8;color:#ffffff;text-decoration:none;border-radius:8px;font-size:15px;font-weight:600;">Reset Password</a>
        </td></tr>
        <tr><td style="padding:0 0 28px 0;"><p style="margin:0;font-size:13px;line-height:20px;color:#6b7280;">If you did not request this, you can safely ignore this email.</p></td></tr>
        <tr><td style="padding:20px 0 0 0;border-top:1px solid #e5e7eb;"><p style="margin:0;font-size:12px;line-height:18px;color:#9ca3af;">ISense &mdash; BIS Certification Assistance Platform</p></td></tr>
      </table>
    </td></tr>
  </table>
</body></html>"""
    send_transactional_email(
        recipient=recipient,
        subject="Reset your ISense password",
        body=plain_body,
        html_body=html_body,
    )


def send_email_otp(
    recipient: str,
    otp: str,
    purpose: str = "EMAIL_VERIFICATION",
    full_name: Optional[str] = None,
) -> None:
    expiry_minutes = max(1, OTP_TTL_SECONDS // 60)
    subject, plain_body, html_body = build_otp_email_content(
        otp=otp,
        purpose=purpose,
        expiry_minutes=expiry_minutes,
        recipient_name=full_name,
    )
    send_transactional_email(
        recipient=recipient,
        subject=subject,
        body=plain_body,
        html_body=html_body,
    )


def send_registration_email_otp(recipient: str, otp: str, full_name: str) -> None:
    send_email_otp(
        recipient=recipient,
        otp=otp,
        purpose="EMAIL_VERIFICATION",
        full_name=full_name,
    )


class _SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter."""

    def __init__(self):
        self._lock = threading.Lock()
        self._hits: Dict[str, List[float]] = {}

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            entries = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(entries) >= limit:
                self._hits[key] = entries
                return False
            entries.append(now)
            self._hits[key] = entries
            return True

    def count(self, key: str, window_seconds: int) -> int:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            entries = [t for t in self._hits.get(key, []) if t > cutoff]
            self._hits[key] = entries
            return len(entries)

    def record(self, key: str, window_seconds: int) -> int:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            entries = [t for t in self._hits.get(key, []) if t > cutoff]
            entries.append(now)
            self._hits[key] = entries
            return len(entries)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


_api_rate_limiter = _SlidingWindowRateLimiter()
_login_rate_limiter = _SlidingWindowRateLimiter()
_failed_login_tracker = _SlidingWindowRateLimiter()
_chat_rate_limiter = _SlidingWindowRateLimiter()
_upload_rate_limiter = _SlidingWindowRateLimiter()


def _get_client_ip(request: Optional[Request]) -> str:
    if not request:
        return "unknown"
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _is_https_request(request: Optional[Request]) -> bool:
    if not request:
        return False
    proto = (request.headers.get("x-forwarded-proto") or "").strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _set_auth_cookies(response: Response, request: Optional[Request], token: str) -> None:
    secure_flag = _is_https_request(request)
    max_age = int(os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")) * 60
    csrf_token = secrets.token_urlsafe(24)
    response.set_cookie(
        key="isense_session",
        value=token,
        httponly=True,
        secure=secure_flag,
        samesite="lax",
        path="/",
        max_age=max_age,
    )
    response.set_cookie(
        key="isense_csrf",
        value=csrf_token,
        httponly=False,
        secure=secure_flag,
        samesite="lax",
        path="/",
        max_age=max_age,
    )


def _clear_auth_cookies(response: Response, request: Optional[Request]) -> None:
    secure_flag = _is_https_request(request)
    response.delete_cookie(key="isense_session", path="/", samesite="lax", secure=secure_flag)
    response.delete_cookie(key="isense_csrf", path="/", samesite="lax", secure=secure_flag)


def get_current_auth_user(
    request: Request,
    authorization: Optional[str] = Header(None)
) -> Optional[Dict[str, Any]]:
    """Resolve users from Bearer JWT or HttpOnly session cookie (with CSRF check on cookie mutations)."""
    token = ""
    used_cookie = False
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    elif request and request.cookies.get("isense_session"):
        token = request.cookies.get("isense_session", "").strip()
        used_cookie = True

    if not token:
        return None

    if used_cookie and request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        csrf_cookie = request.cookies.get("isense_csrf", "")
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(status_code=403, detail="CSRF verification failed.")

    claims = decode_access_token(token)
    if not claims:
        return None

    session_id = claims.get("jti")
    user_id = claims.get("sub")

    if not session_id or sessions_db.get(session_id) != user_id:
        return None

    if registration_store.is_user_deleted(user_id):
        sessions_db.pop(session_id, None)
        return None

    user = users_db.get(user_id)
    if not user:
        return None
    if get_database_url():
        try:
            with get_rls_db(str(user_id), normalize_role(user)) as pg_session:
                db_session = pg_session.get(PgUserSession, str(session_id))
                if not db_session or db_session.user_id != user_id or db_session.revoked:
                    sessions_db.pop(session_id, None)
                    return None
                if db_session.device_id:
                    device_row = pg_session.get(TrustedDevice, db_session.device_id)
                    if not device_row or device_row.revoked_at is not None:
                        sessions_db.pop(session_id, None)
                        return None
        except Exception:
            logger.exception("Persistent session validation failed for user %s.", user_id)
            return None
    if user.get("accountStatus") in {"pending_verification", "deleting", "suspended"} or user.get("emailVerified") is False or user.get("whatsappVerified") is False:
        if user.get("accountStatus") == "suspended":
            sessions_db.pop(session_id, None)
        return None
    return user
def _is_reviewer_assigned_to_app(reviewer_id: Optional[str], app_id: str) -> bool:
    if not reviewer_id or not app_id:
        return False
    app_low = app_id.lower()
    if any(
        a.get("reviewerId") == reviewer_id
        and a.get("status") == "active"
        and (a.get("applicationId") or "").lower() == app_low
        for a in reviewer_assignments_db
    ):
        return True
    rev_user = users_db.get(reviewer_id)
    if isinstance(rev_user, dict):
        assigned = rev_user.get("assignedApplications") or []
        return any(str(aid).lower() == app_low for aid in assigned)
    return False


def require_application_access(
    app_id: str,
    current_user: Optional[Dict[str, Any]],
    *,
    allow_assigned_reviewer: bool = False,
    allow_admin: bool = False,
) -> Dict[str, Any]:
    """Require authentication and verify ownership (or explicit assigned-reviewer / admin read access)."""

    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    target_app = next(
        (
            app for app in applications_db
            if app.get("id", "").lower() == app_id.lower()
        ),
        None
    )

    if not target_app:
        raise HTTPException(
            status_code=404,
            detail="Application not found."
        )

    if target_app.get("userId") == current_user.get("id"):
        return target_app

    if allow_admin and _is_admin(current_user):
        return target_app

    if allow_assigned_reviewer and normalize_role(current_user) == "reviewer":
        if _is_reviewer_assigned_to_app(current_user.get("id"), target_app.get("id", "")):
            return target_app

    raise HTTPException(
        status_code=403,
        detail="Access denied. You can only access your own applications."
    )

# Request models

class MfaSetupRequest(BaseModel):
    currentPassword: str


class MfaCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class MfaDisableRequest(BaseModel):
    currentPassword: str
    code: str = Field(min_length=6, max_length=32)


class LoginMfaVerifyRequest(BaseModel):
    challengeToken: str = Field(min_length=20, max_length=256)
    code: str = Field(min_length=6, max_length=32)


class PasskeyRegistrationVerifyRequest(BaseModel):
    challengeToken: str = Field(min_length=20, max_length=256)
    credential: Dict[str, Any]


class PasskeyAuthenticationOptionsRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class PasskeyAuthenticationVerifyRequest(BaseModel):
    challengeToken: str = Field(min_length=20, max_length=256)
    credential: Dict[str, Any]


class PasskeyDeleteRequest(BaseModel):
    currentPassword: str


# Stage 2.18: browser-device recognition. This cookie is a recognition signal,
# not a substitute for password, MFA, or account-recovery verification.
_DEVICE_COOKIE_NAME = "isense_device"
_DEVICE_COOKIE_MAX_AGE = 60 * 60 * 24 * 30


def _device_label(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "edg/" in ua:
        browser = "Microsoft Edge"
    elif "chrome/" in ua and "chromium" not in ua:
        browser = "Chrome"
    elif "firefox/" in ua:
        browser = "Firefox"
    elif "safari/" in ua and "chrome/" not in ua:
        browser = "Safari"
    else:
        browser = "Unknown browser"

    if "windows" in ua:
        platform = "Windows"
    elif "mac os" in ua or "macintosh" in ua:
        platform = "macOS"
    elif "android" in ua:
        platform = "Android"
    elif "iphone" in ua or "ipad" in ua:
        platform = "iOS"
    elif "linux" in ua:
        platform = "Linux"
    else:
        platform = "Unknown device"
    return f"{browser} on {platform}"[:160]


def _set_device_cookie(response: Response, request: Request, raw_token: str) -> None:
    response.set_cookie(
        key=_DEVICE_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        path="/",
        max_age=_DEVICE_COOKIE_MAX_AGE,
    )



def _same_ip_network(left: str, right: str) -> bool:
    try:
        a, b = ipaddress.ip_address(left), ipaddress.ip_address(right)
        if a.version != b.version:
            return False
        prefix = 24 if a.version == 4 else 64
        return ipaddress.ip_network(f"{a}/{prefix}", strict=False) == ipaddress.ip_network(f"{b}/{prefix}", strict=False)
    except ValueError:
        return bool(left and right and hmac.compare_digest(left, right))


def _is_trusted_device(user: Dict[str, Any], request: Request) -> bool:
    if not get_database_url():
        return False
    raw_token = (request.cookies.get(_DEVICE_COOKIE_NAME) or "").strip()
    if not raw_token:
        return False
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    user_id, role = str(user.get("id") or ""), normalize_role(user)
    try:
        with get_rls_db(user_id, role) as pg_session:
            device = pg_session.query(TrustedDevice).filter(
                TrustedDevice.user_id == user_id,
                TrustedDevice.device_token_hash == token_hash,
                TrustedDevice.revoked_at.is_(None),
            ).one_or_none()
            if device is None:
                return False
            # An IP change is a risk signal, not a permanent block. It triggers
            # the same short-lived step-up flow and refreshes the recorded IP.
            current_ip = _get_client_ip(request)[:64]
            return not device.last_ip or _same_ip_network(str(device.last_ip), current_ip)
    except Exception:
        logger.exception("Trusted-device lookup failed for user %s.", user_id)
        return False


def _create_login_challenge(user: Dict[str, Any], request: Request, response: Response, challenge_type: str) -> Dict[str, Any]:
    if not get_database_url():
        raise HTTPException(status_code=503, detail="Secure login verification requires the configured PostgreSQL database.")
    raw_challenge = f"{user['id']}:{secrets.token_urlsafe(32)}"
    token_hash = hashlib.sha256(raw_challenge.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    otp = f"{secrets.randbelow(900000) + 100000}" if challenge_type == "email" else None
    otp_salt = secrets.token_hex(16) if otp else None
    otp_hash = hashlib.pbkdf2_hmac("sha256", otp.encode("utf-8"), bytes.fromhex(otp_salt), 120_000).hex() if otp and otp_salt else None
    browser_binding = secrets.token_urlsafe(32)
    device_hash = hashlib.sha256(browser_binding.encode("utf-8")).hexdigest()
    response.set_cookie(
        key="isense_login_challenge",
        value=browser_binding,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        path="/",
        max_age=600,
    )
    user_id, role = str(user["id"]), normalize_role(user)
    challenge = LoginChallenge(
        token_hash=token_hash,
        user_id=user_id,
        challenge_type=challenge_type,
        otp_hash=otp_hash,
        otp_salt=otp_salt,
        browser_binding_hash=device_hash,
        user_agent=(request.headers.get("user-agent") or "")[:512],
        ip_address=_get_client_ip(request)[:64],
        expires_at=now + timedelta(minutes=10),
        attempts=0,
        max_attempts=5,
    )
    try:
        with get_rls_db(user_id, role) as pg_session:
            pg_session.query(LoginChallenge).filter(
                LoginChallenge.user_id == user_id,
                LoginChallenge.expires_at <= now,
            ).delete(synchronize_session=False)
            pg_session.add(challenge)
    except Exception:
        logger.exception("Could not persist login verification challenge for %s.", user_id)
        raise HTTPException(status_code=503, detail="Unable to start secure login verification. Please try again.")
    if otp:
        try:
            send_email_otp(
                recipient=user.get("email", ""),
                otp=otp,
                purpose="LOGIN_VERIFICATION",
                full_name=user.get("fullName"),
            )
        except Exception:
            try:
                with get_rls_db(user_id, role) as pg_session:
                    row = pg_session.get(LoginChallenge, token_hash)
                    if row:
                        pg_session.delete(row)
            except Exception:
                logger.exception("Could not clean up undelivered login challenge.")
            raise HTTPException(status_code=502, detail="Unable to send the login verification code. Please try again.")
    return {
        "mfaRequired": True,
        "challengeToken": raw_challenge,
        "challengeType": challenge_type,
        "message": "Enter the verification code to complete sign-in.",
    }


def _bind_session_to_device(session_id: str, user_id: str, role: str, device_id: Optional[str]) -> None:
    if not get_database_url() or not device_id:
        return
    try:
        with get_rls_db(user_id, role) as pg_session:
            session_row = pg_session.get(PgUserSession, session_id)
            if session_row and session_row.user_id == user_id:
                session_row.device_id = device_id
    except Exception:
        logger.exception("Could not bind login session to trusted device for user %s.", user_id)


def _remember_and_bind_login_device(user: Dict[str, Any], request: Request, response: Response, session_id: str) -> bool:
    recognised = _remember_login_device(user, request, response)
    raw_token = (request.cookies.get(_DEVICE_COOKIE_NAME) or "").strip()
    if response.headers.get("set-cookie") and "isense_device=" in response.headers.get("set-cookie", ""):
        raw_token = response.headers["set-cookie"].split("isense_device=", 1)[1].split(";", 1)[0]
    if get_database_url() and raw_token:
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        try:
            with get_rls_db(str(user["id"]), normalize_role(user)) as pg_session:
                device = pg_session.query(TrustedDevice).filter(
                    TrustedDevice.user_id == str(user["id"]),
                    TrustedDevice.device_token_hash == token_hash,
                    TrustedDevice.revoked_at.is_(None),
                ).one_or_none()
                if device:
                    _bind_session_to_device(session_id, str(user["id"]), normalize_role(user), device.id)
                    if not recognised:
                        _emit_user_notification(
                            recipient_user_id=str(user["id"]),
                            event_type="security_new_device_login",
                            title="New device signed in to ISense",
                            message=f"A new sign-in was recorded from {device.device_name}. If this was not you, review your account security and sign out other sessions.",
                            link_url="/settings?section=security",
                            idempotency_key=f"security-new-device:{session_id}",
                        )
        except Exception:
            logger.exception("Could not complete device/session binding for user %s.", user.get("id"))
    return recognised

def _remember_login_device(user: Dict[str, Any], request: Request, response: Response) -> bool:
    """Refresh a remembered browser or register it after successful password login."""
    if not get_database_url():
        return False

    user_id = str(user.get("id") or "").strip()
    role = normalize_role(user)
    if not user_id or role not in {"manufacturer", "reviewer", "admin", "security_admin", "super_admin"}:
        return False

    raw_token = (request.cookies.get(_DEVICE_COOKIE_NAME) or "").strip()
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest() if raw_token else ""
    user_agent = (request.headers.get("user-agent") or "")[:512]
    ip_address = _get_client_ip(request)[:64]
    now = datetime.now(timezone.utc)
    recognised = False

    try:
        with get_rls_db(user_id, role) as pg_session:
            device = None
            if token_hash:
                device = (
                    pg_session.query(TrustedDevice)
                    .filter(
                        TrustedDevice.user_id == user_id,
                        TrustedDevice.device_token_hash == token_hash,
                        TrustedDevice.revoked_at.is_(None),
                    )
                    .with_for_update()
                    .one_or_none()
                )
            if device is not None:
                recognised = True
                device.last_seen_at = now
                device.last_login_at = now
                device.last_ip = ip_address
                device.user_agent = user_agent
                device.device_name = _device_label(user_agent)
            else:
                raw_token = secrets.token_urlsafe(32)
                new_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
                pg_session.add(
                    TrustedDevice(
                        id=f"dev-{uuid.uuid4().hex}",
                        user_id=user_id,
                        device_token_hash=new_hash,
                        device_name=_device_label(user_agent),
                        user_agent=user_agent,
                        last_ip=ip_address,
                        created_at=now,
                        last_seen_at=now,
                        last_login_at=now,
                    )
                )
                _set_device_cookie(response, request, raw_token)
        return recognised
    except Exception:
        logger.exception("Trusted-device recognition could not be persisted for user %s.", user_id)
        return False


@app.post("/api/auth/login/verify")
def verify_login_challenge(payload: LoginMfaVerifyRequest, request: Request, response: Response):
    raw = payload.challengeToken.strip()
    try:
        user_id, nonce = raw.split(":", 1)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid or expired verification challenge.")
    if not user_id or len(nonce) < 32:
        raise HTTPException(status_code=400, detail="Invalid or expired verification challenge.")
    token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    user = users_db.get(user_id)
    if not user or registration_store.is_user_deleted(user_id):
        raise HTTPException(status_code=400, detail="Invalid or expired verification challenge.")
    if (user.get("accountStatus") or "active").lower() != "active" or user.get("isActive") is False or user.get("emailVerified") is False or user.get("whatsappVerified") is False:
        raise HTTPException(status_code=403, detail="Account is not currently eligible to sign in.")
    if not _login_rate_limiter.allow(f"step-up:{user_id}:{_get_client_ip(request)}", 10, 300):
        raise HTTPException(status_code=429, detail="Too many verification attempts. Please wait and try again.", headers={"Retry-After": "300"})

    now = datetime.now(timezone.utc)
    accepted = False
    challenge_error = False
    try:
        with get_rls_db(user_id, normalize_role(user)) as pg_session:
            challenge = pg_session.query(LoginChallenge).filter(
                LoginChallenge.token_hash == token_hash,
                LoginChallenge.user_id == user_id,
            ).with_for_update().one_or_none()
            browser_binding = (request.cookies.get("isense_login_challenge") or "").strip()
            browser_binding_hash = hashlib.sha256(browser_binding.encode("utf-8")).hexdigest() if browser_binding else ""
            if (
                not challenge
                or challenge.consumed_at is not None
                or challenge.expires_at <= now
                or challenge.attempts >= challenge.max_attempts
                or not challenge.browser_binding_hash
                or not hmac.compare_digest(challenge.browser_binding_hash, browser_binding_hash)
            ):
                challenge_error = True
            else:
                challenge.attempts += 1
                if challenge.challenge_type == "email":
                    candidate = hashlib.pbkdf2_hmac(
                        "sha256",
                        payload.code.strip().encode("utf-8"),
                        bytes.fromhex(challenge.otp_salt or ""),
                        120_000,
                    ).hex()
                    accepted = bool(challenge.otp_hash and hmac.compare_digest(candidate, challenge.otp_hash))
                else:
                    security = pg_session.get(AccountSecurity, user_id)
                    if security and security.totp_enabled and security.totp_secret_enc:
                        secret = decrypt_totp_secret(security.totp_secret_enc)
                        accepted = verify_totp(secret, payload.code)
                        if not accepted:
                            consumed, remaining = consume_recovery_code(payload.code, security.recovery_codes_json or [])
                            if consumed:
                                security.recovery_codes_json = remaining
                                accepted = True
                if accepted:
                    challenge.consumed_at = now
    except Exception:
        logger.exception("Login MFA verification failed for user %s.", user_id)
        raise HTTPException(status_code=503, detail="Unable to verify sign-in. Please try again.")

    if challenge_error:
        raise HTTPException(status_code=400, detail="Invalid or expired verification challenge.")
    if not accepted:
        _record_audit_log(
            actor=user,
            action="login_step_up_failed",
            target_type="user",
            target_id=user_id,
            outcome="failure",
            request=request,
        )
        raise HTTPException(status_code=401, detail="Verification code is incorrect or expired.")

    _failed_login_tracker.reset(f"fail:{(user.get('email') or '').strip().lower()}")
    client_ip = _get_client_ip(request)
    previous_ip = user.get("lastLoginIp")
    previous_activity = user.get("lastActivityAt")
    user["lastLoginIp"] = client_ip
    user["lastActivityAt"] = now.isoformat()
    token, session_id = create_access_token(user_id)
    sessions_db[session_id] = user_id
    try:
        save_state_strict()
    except Exception:
        sessions_db.pop(session_id, None)
        if previous_ip is None:
            user.pop("lastLoginIp", None)
        else:
            user["lastLoginIp"] = previous_ip
        if previous_activity is None:
            user.pop("lastActivityAt", None)
        else:
            user["lastActivityAt"] = previous_activity
        raise critical_persistence_error()
    if previous_ip and not _same_ip_network(str(previous_ip), client_ip):
        _record_audit_log(actor=user, action="new_ip_login_alert", target_type="user", target_id=user_id, outcome="success", details={"previousIp": previous_ip, "newIp": client_ip}, request=request)
        _emit_user_notification(
            recipient_user_id=user_id,
            event_type="security_new_ip_login",
            title="Sign-in from a new network",
            message="Your ISense account was accessed from a new network after verification. If this was not you, review your devices and sign out other sessions.",
            link_url="/settings?section=security",
            idempotency_key=f"security-new-ip:{session_id}",
        )
    recognised = _remember_and_bind_login_device(user, request, response, session_id)
    if not recognised:
        _record_audit_log(
            actor=user,
            action="new_device_login",
            target_type="user",
            target_id=user_id,
            outcome="success",
            details={"ip": client_ip, "device": _device_label(request.headers.get("user-agent", ""))},
            request=request,
        )
    _record_audit_log(
        actor=user,
        action="login_success_after_step_up",
        target_type="session",
        target_id=session_id,
        outcome="success",
        details={"ip": client_ip, "verificationMethod": "totp_or_email"},
        request=request,
    )
    response.delete_cookie(
        key="isense_login_challenge",
        path="/",
        samesite="lax",
        secure=_is_https_request(request),
    )
    _set_auth_cookies(response, request, token)
    return {"user": sanitize_user(user), "token": token}


@app.get("/api/security/totp/status")
def totp_status(current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    try:
        with get_rls_db(uid, role) as pg_session:
            record = pg_session.get(AccountSecurity, uid)
            return {"enabled": bool(record and record.totp_enabled), "recoveryCodesRemaining": len(record.recovery_codes_json or []) if record else 0}
    except Exception:
        logger.exception("TOTP status lookup failed for %s.", uid)
        raise HTTPException(status_code=503, detail="Unable to load two-step verification status.")


@app.post("/api/security/totp/setup")
def setup_totp(
    payload: MfaSetupRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not verify_password(payload.currentPassword, current_user.get("passwordHash", "")):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    try:
        secret = generate_totp_secret()
        encrypted = encrypt_totp_secret(secret)
        with get_rls_db(uid, role) as pg_session:
            record = pg_session.get(AccountSecurity, uid)
            if record is None:
                record = AccountSecurity(user_id=uid)
                pg_session.add(record)
            if record.totp_enabled:
                raise HTTPException(status_code=409, detail="Authenticator verification is already enabled.")
            record.pending_totp_secret_enc = encrypted
            record.pending_totp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
        return {"secret": secret, "otpauthUri": totp_uri(secret, current_user.get("email", "")), "message": "Add this account to your authenticator app, then verify a code to enable two-step verification."}
    except HTTPException:
        raise
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("TOTP setup failed for %s.", uid)
        raise HTTPException(status_code=503, detail="Unable to start authenticator setup.")


@app.post("/api/security/totp/enable")
def enable_totp(
    payload: MfaCodeRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    codes: List[str] = []
    try:
        with get_rls_db(uid, role) as pg_session:
            record = pg_session.get(AccountSecurity, uid)
            if not record or not record.pending_totp_secret_enc:
                raise HTTPException(status_code=409, detail="Start authenticator setup before enabling it.")
            if not record.pending_totp_expires_at or record.pending_totp_expires_at <= datetime.now(timezone.utc):
                record.pending_totp_secret_enc = None
                record.pending_totp_expires_at = None
                raise HTTPException(status_code=410, detail="Authenticator setup expired. Start setup again.")
            secret = decrypt_totp_secret(record.pending_totp_secret_enc)
            if not verify_totp(secret, payload.code):
                raise HTTPException(status_code=400, detail="Authenticator code is incorrect.")
            codes = generate_recovery_codes()
            record.totp_secret_enc = record.pending_totp_secret_enc
            record.pending_totp_secret_enc = None
            record.pending_totp_expires_at = None
            record.totp_enabled = True
            record.recovery_codes_json = [hash_recovery_code(code) for code in codes]
        _record_audit_log(actor=current_user, action="totp_enabled", target_type="user", target_id=uid, outcome="success")
        return {"enabled": True, "recoveryCodes": codes}
    except HTTPException:
        raise
    except Exception:
        logger.exception("TOTP enable failed for %s.", uid)
        raise HTTPException(status_code=503, detail="Unable to enable authenticator verification.")


@app.post("/api/security/totp/disable")
def disable_totp(
    payload: MfaDisableRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not verify_password(payload.currentPassword, current_user.get("passwordHash", "")):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    try:
        with get_rls_db(uid, role) as pg_session:
            record = pg_session.get(AccountSecurity, uid)
            if not record or not record.totp_enabled or not record.totp_secret_enc:
                raise HTTPException(status_code=409, detail="Two-step verification is not enabled.")
            secret = decrypt_totp_secret(record.totp_secret_enc)
            valid_code = verify_totp(secret, payload.code)
            if not valid_code:
                valid_code, remaining_codes = consume_recovery_code(payload.code, record.recovery_codes_json or [])
                if valid_code:
                    record.recovery_codes_json = remaining_codes
            if not valid_code:
                raise HTTPException(status_code=400, detail="Authenticator or recovery code is incorrect.")
            record.totp_enabled = False
            record.totp_secret_enc = None
            record.pending_totp_secret_enc = None
            record.pending_totp_expires_at = None
            record.recovery_codes_json = []
        _record_audit_log(actor=current_user, action="totp_disabled", target_type="user", target_id=uid, outcome="success")
        return {"enabled": False}
    except HTTPException:
        raise
    except Exception:
        logger.exception("TOTP disable failed for %s.", uid)
        raise HTTPException(status_code=503, detail="Unable to disable authenticator verification.")


@app.post("/api/security/totp/recovery-codes")
def regenerate_recovery_codes(
    payload: MfaCodeRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    codes: List[str] = []
    try:
        with get_rls_db(uid, role) as pg_session:
            record = pg_session.get(AccountSecurity, uid)
            if not record or not record.totp_enabled or not record.totp_secret_enc:
                raise HTTPException(status_code=409, detail="Enable two-step verification first.")
            secret = decrypt_totp_secret(record.totp_secret_enc)
            valid_code = verify_totp(secret, payload.code)
            if not valid_code:
                valid_code, remaining_codes = consume_recovery_code(payload.code, record.recovery_codes_json or [])
                if valid_code:
                    record.recovery_codes_json = remaining_codes
            if not valid_code:
                raise HTTPException(status_code=400, detail="Authenticator or recovery code is incorrect.")
            codes = generate_recovery_codes()
            record.recovery_codes_json = [hash_recovery_code(code) for code in codes]
        _record_audit_log(actor=current_user, action="totp_recovery_codes_regenerated", target_type="user", target_id=uid, outcome="success")
        return {"recoveryCodes": codes}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Recovery-code regeneration failed for %s.", uid)
        raise HTTPException(status_code=503, detail="Unable to regenerate recovery codes.")


def _webauthn_settings() -> Tuple[str, str]:
    configured_origin = (os.getenv("WEBAUTHN_ORIGIN") or os.getenv("FRONTEND_URL") or "").strip().rstrip("/")
    parsed = urlsplit(configured_origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(status_code=503, detail="WEBAUTHN_ORIGIN or FRONTEND_URL must be configured for passkeys.")
    rp_id = (os.getenv("WEBAUTHN_RP_ID") or parsed.hostname).strip().lower()
    if not rp_id or (parsed.hostname != rp_id and not parsed.hostname.endswith("." + rp_id)):
        raise HTTPException(status_code=503, detail="WEBAUTHN_RP_ID does not match the configured frontend origin.")
    if is_production_environment and parsed.scheme != "https":
        raise HTTPException(status_code=503, detail="Passkeys require an HTTPS frontend in production.")
    return rp_id, configured_origin


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(raw: str) -> bytes:
    return base64.urlsafe_b64decode(raw + ("=" * ((4 - len(raw) % 4) % 4)))


def _save_webauthn_challenge(user_id: str, role: str, purpose: str, challenge: bytes) -> str:
    raw_token = f"{user_id}:{secrets.token_urlsafe(32)}"
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    row = WebAuthnChallenge(
        challenge_hash=token_hash,
        user_id=user_id,
        challenge=_b64url_encode(challenge),
        purpose=purpose,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    with get_rls_db(user_id, role) as pg_session:
        pg_session.query(WebAuthnChallenge).filter(
            WebAuthnChallenge.user_id == user_id,
            WebAuthnChallenge.expires_at <= datetime.now(timezone.utc),
        ).delete(synchronize_session=False)
        pg_session.add(row)
    return raw_token


@app.post("/api/security/passkeys/registration-options")
def passkey_registration_options(
    payload: MfaSetupRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not verify_password(payload.currentPassword, current_user.get("passwordHash", "")):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    if not get_database_url():
        raise HTTPException(status_code=503, detail="Passkey registration requires PostgreSQL.")
    try:
        from webauthn import generate_registration_options
        from webauthn.helpers import options_to_json
        from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement, PublicKeyCredentialDescriptor

        uid, role = str(current_user["id"]), normalize_role(current_user)
        rp_id, _origin = _webauthn_settings()
        with get_rls_db(uid, role) as pg_session:
            existing = pg_session.query(PasskeyCredential).filter(
                PasskeyCredential.user_id == uid,
                PasskeyCredential.revoked_at.is_(None),
            ).all()
        options = generate_registration_options(
            rp_id=rp_id,
            rp_name="ISense",
            user_id=uid.encode("utf-8"),
            user_name=current_user.get("email", uid),
            user_display_name=current_user.get("fullName", current_user.get("email", uid)),
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=_b64url_decode(row.credential_id))
                for row in existing
            ],
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
        )
        challenge_token = _save_webauthn_challenge(uid, role, "registration", options.challenge)
        return {"challengeToken": challenge_token, "options": json.loads(options_to_json(options))}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Passkey registration options failed.")
        raise HTTPException(status_code=503, detail="Unable to start passkey registration.")


@app.post("/api/security/passkeys/registration-verify")
def passkey_registration_verify(
    payload: PasskeyRegistrationVerifyRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    try:
        from webauthn import verify_registration_response
        uid, role = str(current_user["id"]), normalize_role(current_user)
        raw = payload.challengeToken.strip()
        challenge_user_id, nonce = raw.split(":", 1)
        if challenge_user_id != uid or len(nonce) < 32:
            raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge.")
        token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        rp_id, origin = _webauthn_settings()
        with get_rls_db(uid, role) as pg_session:
            challenge = pg_session.query(WebAuthnChallenge).filter(
                WebAuthnChallenge.challenge_hash == token_hash,
                WebAuthnChallenge.user_id == uid,
                WebAuthnChallenge.purpose == "registration",
                WebAuthnChallenge.consumed_at.is_(None),
                WebAuthnChallenge.expires_at > datetime.now(timezone.utc),
            ).with_for_update().one_or_none()
            if not challenge:
                raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge.")
            verified = verify_registration_response(
                credential=payload.credential,
                expected_challenge=_b64url_decode(challenge.challenge),
                expected_rp_id=rp_id,
                expected_origin=origin,
                require_user_verification=True,
            )
            credential_id = _b64url_encode(verified.credential_id)
            duplicate = pg_session.query(PasskeyCredential).filter(
                PasskeyCredential.credential_id == credential_id
            ).with_for_update().one_or_none()
            if duplicate:
                if duplicate.user_id != uid:
                    raise HTTPException(status_code=409, detail="This passkey is already registered to another account.")
                if duplicate.revoked_at is None:
                    raise HTTPException(status_code=409, detail="This passkey is already registered.")
                duplicate.revoked_at = None
                duplicate.public_key = _b64url_encode(verified.credential_public_key)
                duplicate.sign_count = verified.sign_count
                duplicate.last_used_at = None
            else:
                pg_session.add(PasskeyCredential(
                    id=f"pk-{uuid.uuid4().hex}",
                    user_id=uid,
                    credential_id=credential_id,
                    public_key=_b64url_encode(verified.credential_public_key),
                    sign_count=verified.sign_count,
                    device_name="Passkey",
                ))
            challenge.consumed_at = datetime.now(timezone.utc)
        _record_audit_log(actor=current_user, action="passkey_registered", target_type="user", target_id=uid, outcome="success")
        return {"message": "Passkey registered successfully."}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Passkey registration verification failed.")
        raise HTTPException(status_code=400, detail="Passkey registration could not be verified.")


@app.post("/api/security/passkeys/authentication-options")
def passkey_authentication_options(payload: PasskeyAuthenticationOptionsRequest, request: Request):
    email = payload.email.strip().lower()
    if not _login_rate_limiter.allow(f"passkey-options:{_get_client_ip(request)}", 10, 300):
        raise HTTPException(status_code=429, detail="Too many passkey attempts. Please wait and try again.", headers={"Retry-After": "300"})
    user = next((item for item in users_db.values() if (item.get("email") or "").strip().lower() == email), None)
    if not user or (is_production() and is_demo_user(user)) or registration_store.is_user_deleted(user.get("id")):
        raise HTTPException(status_code=400, detail="Passkey sign-in is unavailable for this account.")
    if (user.get("accountStatus") or "active").lower() != "active" or user.get("isActive") is False or user.get("emailVerified") is False or user.get("whatsappVerified") is False:
        raise HTTPException(status_code=403, detail="Account is not currently eligible to sign in.")
    try:
        from webauthn import generate_authentication_options
        from webauthn.helpers import options_to_json
        from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

        uid, role = str(user["id"]), normalize_role(user)
        rp_id, _origin = _webauthn_settings()
        with get_rls_db(uid, role) as pg_session:
            credentials = pg_session.query(PasskeyCredential).filter(
                PasskeyCredential.user_id == uid,
                PasskeyCredential.revoked_at.is_(None),
            ).all()
        if not credentials:
            raise HTTPException(status_code=400, detail="Passkey sign-in is unavailable for this account.")
        options = generate_authentication_options(
            rp_id=rp_id,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=_b64url_decode(item.credential_id))
                for item in credentials
            ],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        challenge_token = _save_webauthn_challenge(uid, role, "authentication", options.challenge)
        return {"challengeToken": challenge_token, "options": json.loads(options_to_json(options))}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Passkey authentication options failed.")
        raise HTTPException(status_code=503, detail="Unable to start passkey sign-in.")


@app.post("/api/security/passkeys/authentication-verify")
def passkey_authentication_verify(
    payload: PasskeyAuthenticationVerifyRequest,
    request: Request,
    response: Response,
):
    if not _login_rate_limiter.allow(f"passkey-verify:{_get_client_ip(request)}", 10, 300):
        raise HTTPException(status_code=429, detail="Too many passkey attempts. Please wait and try again.", headers={"Retry-After": "300"})
    try:
        from webauthn import verify_authentication_response
        raw = payload.challengeToken.strip()
        uid, nonce = raw.split(":", 1)
        if len(nonce) < 32:
            raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge.")
        user = users_db.get(uid)
        if not user or registration_store.is_user_deleted(uid):
            raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge.")
        if (user.get("accountStatus") or "active").lower() != "active" or user.get("isActive") is False or user.get("emailVerified") is False or user.get("whatsappVerified") is False:
            raise HTTPException(status_code=403, detail="Account is not currently eligible to sign in.")
        role = normalize_role(user)
        token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        credential_id = str(payload.credential.get("id") or "")
        if not credential_id:
            raise HTTPException(status_code=400, detail="Passkey credential is missing.")
        rp_id, origin = _webauthn_settings()
        with get_rls_db(uid, role) as pg_session:
            challenge = pg_session.query(WebAuthnChallenge).filter(
                WebAuthnChallenge.challenge_hash == token_hash,
                WebAuthnChallenge.user_id == uid,
                WebAuthnChallenge.purpose == "authentication",
                WebAuthnChallenge.consumed_at.is_(None),
                WebAuthnChallenge.expires_at > datetime.now(timezone.utc),
            ).with_for_update().one_or_none()
            credential = pg_session.query(PasskeyCredential).filter(
                PasskeyCredential.user_id == uid,
                PasskeyCredential.credential_id == credential_id,
                PasskeyCredential.revoked_at.is_(None),
            ).with_for_update().one_or_none()
            if not challenge or not credential:
                raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge.")
            verified = verify_authentication_response(
                credential=payload.credential,
                expected_challenge=_b64url_decode(challenge.challenge),
                expected_rp_id=rp_id,
                expected_origin=origin,
                credential_public_key=_b64url_decode(credential.public_key),
                credential_current_sign_count=credential.sign_count,
                require_user_verification=True,
            )
            credential.sign_count = verified.new_sign_count
            credential.last_used_at = datetime.now(timezone.utc)
            challenge.consumed_at = datetime.now(timezone.utc)
        client_ip = _get_client_ip(request)
        previous_ip = user.get("lastLoginIp")
        previous_activity = user.get("lastActivityAt")
        user["lastLoginIp"] = client_ip
        user["lastActivityAt"] = datetime.now(timezone.utc).isoformat()
        token, session_id = create_access_token(uid)
        sessions_db[session_id] = uid
        try:
            save_state_strict()
        except Exception:
            sessions_db.pop(session_id, None)
            if previous_ip is None:
                user.pop("lastLoginIp", None)
            else:
                user["lastLoginIp"] = previous_ip
            if previous_activity is None:
                user.pop("lastActivityAt", None)
            else:
                user["lastActivityAt"] = previous_activity
            raise critical_persistence_error()
        if previous_ip and not _same_ip_network(str(previous_ip), client_ip):
            _record_audit_log(actor=user, action="new_ip_login_alert", target_type="user", target_id=uid, outcome="success", details={"previousIp": previous_ip, "newIp": client_ip}, request=request)
            _emit_user_notification(
                recipient_user_id=uid,
                event_type="security_new_ip_login",
                title="Sign-in from a new network",
                message="Your ISense account was accessed from a new network using a passkey. If this was not you, review your devices and sign out other sessions.",
                link_url="/settings?section=security",
                idempotency_key=f"security-new-ip:{session_id}",
            )
        recognised = _remember_and_bind_login_device(user, request, response, session_id)
        if not recognised:
            _record_audit_log(actor=user, action="new_device_login", target_type="user", target_id=uid, outcome="success", details={"ip": _get_client_ip(request), "authMethod": "passkey"}, request=request)
        _record_audit_log(actor=user, action="passkey_login_success", target_type="session", target_id=session_id, outcome="success", request=request)
        _set_auth_cookies(response, request, token)
        return {"user": sanitize_user(user), "token": token}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Passkey authentication failed.")
        raise HTTPException(status_code=401, detail="Passkey sign-in could not be verified.")


@app.get("/api/security/passkeys")
def list_passkeys(current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    with get_rls_db(uid, role) as pg_session:
        rows = pg_session.query(PasskeyCredential).filter(
            PasskeyCredential.user_id == uid,
            PasskeyCredential.revoked_at.is_(None),
        ).order_by(PasskeyCredential.created_at.desc()).all()
        return {"passkeys": [{"id": row.id, "deviceName": row.device_name, "createdAt": row.created_at.isoformat(), "lastUsedAt": row.last_used_at.isoformat() if row.last_used_at else None} for row in rows]}


@app.delete("/api/security/passkeys/{passkey_id}")
def revoke_passkey(
    passkey_id: str,
    payload: PasskeyDeleteRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not verify_password(payload.currentPassword, current_user.get("passwordHash", "")):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    uid, role = str(current_user["id"]), normalize_role(current_user)
    with get_rls_db(uid, role) as pg_session:
        row = pg_session.query(PasskeyCredential).filter(
            PasskeyCredential.id == passkey_id,
            PasskeyCredential.user_id == uid,
            PasskeyCredential.revoked_at.is_(None),
        ).with_for_update().one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail="Passkey not found.")
        row.revoked_at = datetime.now(timezone.utc)
    _record_audit_log(actor=current_user, action="passkey_revoked", target_type="user", target_id=uid, outcome="success")
    return {"message": "Passkey removed."}


@app.get("/api/security/activity")
def get_security_activity(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    result = audit_store.query_events(actor=str(current_user["id"]), category="auth", page=1, page_size=50)
    return {"events": result.get("logs", []), "total": result.get("total", 0)}


@app.get("/api/devices")
def list_trusted_devices(
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not get_database_url():
        raise HTTPException(status_code=503, detail="Device management requires the configured PostgreSQL database.")

    user_id = str(current_user.get("id") or "")
    role = normalize_role(current_user)
    raw_token = (request.cookies.get(_DEVICE_COOKIE_NAME) or "").strip()
    current_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest() if raw_token else ""
    try:
        with get_rls_db(user_id, role) as pg_session:
            rows = (
                pg_session.query(TrustedDevice)
                .filter(TrustedDevice.user_id == user_id, TrustedDevice.revoked_at.is_(None))
                .order_by(TrustedDevice.last_seen_at.desc())
                .limit(50)
                .all()
            )
            return {
                "devices": [
                    {
                        "id": row.id,
                        "deviceName": row.device_name,
                        "lastIp": row.last_ip,
                        "createdAt": row.created_at.isoformat() if row.created_at else None,
                        "lastSeenAt": row.last_seen_at.isoformat() if row.last_seen_at else None,
                        "lastLoginAt": row.last_login_at.isoformat() if row.last_login_at else None,
                        "currentDevice": bool(current_hash and hmac.compare_digest(row.device_token_hash, current_hash)),
                    }
                    for row in rows
                ]
            }
    except Exception:
        logger.exception("Trusted-device listing failed for user %s.", user_id)
        raise HTTPException(status_code=503, detail="Unable to load trusted devices. Please try again.")


@app.delete("/api/devices/{device_id}")
def revoke_trusted_device(
    device_id: str,
    request: Request,
    response: Response,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not get_database_url():
        raise HTTPException(status_code=503, detail="Device management requires the configured PostgreSQL database.")

    user_id = str(current_user.get("id") or "")
    role = normalize_role(current_user)
    raw_token = (request.cookies.get(_DEVICE_COOKIE_NAME) or "").strip()
    current_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest() if raw_token else ""
    try:
        with get_rls_db(user_id, role) as pg_session:
            device = (
                pg_session.query(TrustedDevice)
                .filter(TrustedDevice.id == device_id, TrustedDevice.user_id == user_id, TrustedDevice.revoked_at.is_(None))
                .with_for_update()
                .one_or_none()
            )
            if device is None:
                raise HTTPException(status_code=404, detail="Device not found.")
            device.revoked_at = datetime.now(timezone.utc)
            is_current = bool(current_hash and hmac.compare_digest(device.device_token_hash, current_hash))
            bound_sessions = (
                pg_session.query(PgUserSession)
                .filter(PgUserSession.user_id == user_id, PgUserSession.device_id == device.id, PgUserSession.revoked == False)
                .all()
            )
            for bound_session in bound_sessions:
                bound_session.revoked = True
                sessions_db.pop(bound_session.jti, None)
        if is_current:
            response.delete_cookie(
                key=_DEVICE_COOKIE_NAME,
                path="/",
                samesite="lax",
                secure=_is_https_request(request),
            )
        _record_audit_log(
            actor=current_user,
            action="trusted_device_revoked",
            target_type="device",
            target_id=device_id,
            outcome="success",
            request=request,
        )
        return {"message": "Device removed from trusted devices.", "currentDevice": is_current}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Trusted-device revocation failed for user %s.", user_id)
        raise HTTPException(status_code=503, detail="Unable to revoke this device. Please try again.")

class LoginRequest(BaseModel):
    email: str
    password: Optional[str] = None
    isWhatsAppLogin: Optional[bool] = False

class RegisterRequest(BaseModel):
    fullName: str
    email: str
    phone: Optional[str] = None
    userType: str
    organisation: Optional[str] = None
    password: Optional[str] = None


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    newPassword: str
    verificationCode: Optional[str] = None

class CreateAppRequest(BaseModel):
    productName: str
    productCategory: str
    manufacturer: str
    countryOfOrigin: str
    description: str
    standardCode: Optional[str] = None
    standardTitle: Optional[str] = None
    applicantName: Optional[str] = None
    applicantEmail: Optional[str] = None
    modelNumber: Optional[str] = None
    standards: Optional[List[str]] = None
    applicantLegalEntity: Optional[str] = None
    applicantCountry: Optional[str] = None
    countryOfManufacture: Optional[str] = None
    factoryLocation: Optional[str] = None
    certificationScheme: Optional[str] = None
    airRequired: Optional[bool] = None

class AIChatRequest(BaseModel):
    message: str
    applicationId: Optional[str] = None
    context: Optional[str] = None
    conversationId: Optional[str] = None


class ProductQuestionnaireRequest(BaseModel):
    product: str
    conversationId: Optional[str] = None

class UpdateDocStatusRequest(BaseModel):
    status: str
    note: Optional[str] = None

def _document_file_exists_on_disk(doc: Dict[str, Any]) -> bool:
    """Verify the uploaded file exists inside APPLICANT_UPLOADS_DIR."""
    file_path = doc.get("filePath")
    if not file_path or not isinstance(file_path, str):
        return False
    try:
        real_uploads = os.path.realpath(APPLICANT_UPLOADS_DIR)
        real_file = os.path.realpath(file_path)
        return (
            os.path.commonpath([real_uploads, real_file]) == real_uploads
            and os.path.isfile(real_file)
        )
    except OSError:
        return False


def _match_document_for_requirement(
    req: Dict[str, Any],
    app_docs: List[Dict[str, Any]],
    owner_user_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Return the latest valid uploaded document matching req for the owner."""
    req_id = req.get("id")
    req_title = (req.get("title") or "").strip().lower()
    for doc in app_docs:
        if doc.get("status") == "Replaced":
            continue
        doc_owner = doc.get("userId")
        if doc_owner and owner_user_id and doc_owner != owner_user_id:
            continue
        if not _document_file_exists_on_disk(doc):
            continue
        if req_id and doc.get("requirementId") == req_id:
            return doc
        doc_cat = (doc.get("category") or "").strip().lower()
        if req_title and doc_cat and (doc_cat == req_title or doc_cat in req_title or req_title in doc_cat):
            return doc
    return None


def _sync_application_requirements(app_id: str, owner_user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Derive authoritative requirement statuses from actual verified documents on disk."""
    app = next((a for a in applications_db if a.get("id", "").lower() == app_id.lower()), None)
    actual_owner = owner_user_id or (app.get("userId") if app else None)
    reqs = requirements_db.get(app_id, [])
    app_docs = [
        d for d in documents_db
        if d.get("applicationId", "").lower() == app_id.lower()
    ]

    completed_count = 0
    for req in reqs:
        matched_doc = _match_document_for_requirement(req, app_docs, actual_owner)
        if not matched_doc:
            req["documentStatus"] = "NOT UPLOADED"
            req["verificationStatus"] = "NOT UPLOADED"
            req["status"] = "pending"
            req["documentId"] = None
            req["fileName"] = None
            req["uploadedAt"] = None
            req["verificationNote"] = None
            continue

        raw_status = (matched_doc.get("status") or "Uploaded").strip()
        is_self_verified = bool(
            actual_owner and matched_doc.get("verifiedBy") and matched_doc.get("verifiedBy") == actual_owner
        )
        intel_decision = (matched_doc.get("intelligence") or {}).get("decision") or {}
        intel_val_status = intel_decision.get("validationStatus")
        can_satisfy = intel_decision.get("canSatisfyRequirement", True)
        is_unsuitable_doc = intel_val_status == "REJECTED_AS_UNSUITABLE"
        has_reviewer_override = bool(
            raw_status == "Verified"
            and not is_self_verified
            and matched_doc.get("verifiedBy")
            and (not is_unsuitable_doc or len((matched_doc.get("verificationNote") or "").strip()) >= 10)
        )

        if raw_status == "Verified" and not is_self_verified and (can_satisfy is not False or has_reviewer_override):
            req["documentStatus"] = "VERIFIED"
            req["verificationStatus"] = "VERIFIED"
            req["status"] = "completed"
            completed_count += 1
        elif raw_status == "Rejected" or (intel_val_status == "REJECTED_AS_UNSUITABLE" and not has_reviewer_override):
            req["documentStatus"] = "REJECTED"
            req["verificationStatus"] = "REJECTED"
            req["status"] = "pending"
        elif raw_status in ("Under Validation", "Under Review") or is_self_verified:
            req["documentStatus"] = "UNDER REVIEW"
            req["verificationStatus"] = "UNDER REVIEW"
            req["status"] = "in_progress"
        else:
            req["documentStatus"] = "UPLOADED"
            req["verificationStatus"] = "PENDING VERIFICATION"
            req["status"] = "in_progress"

        req["documentId"] = matched_doc.get("id")
        req["fileName"] = matched_doc.get("fileName")
        req["uploadedAt"] = matched_doc.get("uploadedAt")
        req["verificationNote"] = matched_doc.get("verificationNote")
        req["validationStatus"] = intel_val_status

    if app:
        app["requirementsCount"] = {"total": len(reqs), "completed": completed_count}

    return reqs


# Recalculate application progress dynamically
def recalculate_app(app_id: str):
    app = next((a for a in applications_db if a["id"].lower() == app_id.lower()), None)
    if not app:
        return
    owner_id = app.get("userId")
    reqs = _sync_application_requirements(app["id"], owner_id)
    docs = [
        d for d in documents_db
        if d.get("applicationId", "").lower() == app_id.lower()
        and d.get("status") != "Replaced"
        and (not d.get("userId") or not owner_id or d.get("userId") == owner_id)
        and _document_file_exists_on_disk(d)
    ]
    completed_reqs = sum(1 for r in reqs if r.get("status") == "completed")
    verified_docs = [
        d for d in docs
        if d.get("status") == "Verified" and not (owner_id and d.get("verifiedBy") == owner_id)
    ]
    unresolved_rejected = any(
        d.get("status") in {"Rejected", "Resubmission Required"}
        or ((d.get("intelligence") or {}).get("decision") or {}).get("validationStatus") in {"REJECTED_AS_UNSUITABLE", "EXTRACTION_FAILED"}
        for d in docs
    )
    cross_consistency = check_cross_document_consistency(docs)
    app["crossDocumentConsistency"] = cross_consistency
    has_material_conflict = bool(cross_consistency.get("hasMaterialConflict"))

    total_reqs = len(reqs) if reqs else max(len(docs), app.get("totalDocuments", 0))
    completed_count = min(completed_reqs, total_reqs) if reqs else min(len(verified_docs), total_reqs)
    app["totalDocuments"] = total_reqs
    app["completedDocuments"] = completed_count
    app["uploadedDocumentsCount"] = len(docs)
    app["verifiedDocumentsCount"] = len(verified_docs)
    progress_calc = int((completed_count / total_reqs) * 100) if total_reqs > 0 else 0
    if (unresolved_rejected or has_material_conflict) and progress_calc >= 100:
        progress_calc = 90
    app["progress"] = min(progress_calc, 100)
    app["readinessScore"] = app["progress"]
    app["updatedAt"] = datetime.now(timezone.utc).isoformat()
    if total_reqs > 0 and completed_count >= total_reqs and not unresolved_rejected and not has_material_conflict:
        app["status"] = "Dossier Prepared"
        app["currentStage"] = "ISense Dossier Prepared — Official BIS Application Not Submitted"
    elif len(docs) > 0:
        app["status"] = "In Progress"
        app["currentStage"] = "ISense Internal Review & Document Verification"
    else:
        app["status"] = "Documents Pending"
        app["currentStage"] = "Requirement Checklist & Documentation"
    save_state()

# Routes
@app.get("/")
def health_check():
    return {
        "status": "online",
        "service": "ISense BIS Certification Assistance RAG Backend",
        "architecture": "Unified WhatsApp & Web Sync",
        "production_ready": True,
        "storage": "persistent_json",
        "active_clients": len(broadcaster.active_websockets) + len(broadcaster.sse_queues),
        "knowledge_base_chunks": len(rag_engine.chunks),
        "published_standards_catalogue": rag_engine.catalogue.status()
    }
# SSE is disabled until authenticated SSE support is implemented.
@app.get("/api/events")
async def sse_events():
    raise HTTPException(
        status_code=410,
        detail="SSE is disabled. Use authenticated WebSocket connection."
    )

# Authenticated WebSocket for real-time synchronization
@app.websocket("/ws/live")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    authenticated_user_id = None

    try:
        auth_message = await asyncio.wait_for(
            websocket.receive_text(),
            timeout=10
        )

        auth_data = json.loads(auth_message)

        if not isinstance(auth_data, dict) or auth_data.get("type") != "auth":
            await websocket.close(code=4401, reason="Authentication required")
            return

        token = auth_data.get("token")
        claims = decode_access_token(token) if token else None

        if not claims:
            await websocket.close(code=4401, reason="Invalid token")
            return

        session_id = claims.get("jti")
        user_id = claims.get("sub")

        if (
            not session_id
            or not user_id
            or sessions_db.get(session_id) != user_id
            or user_id not in users_db
        ):
            await websocket.close(code=4401, reason="Invalid session")
            return

        authenticated_user_id = user_id
        await broadcaster.connect_ws(websocket, authenticated_user_id)

        await websocket.send_text(json.dumps({
            "type": "authenticated",
            "message": "Real-time connection authenticated"
        }))

        while True:
            message = await websocket.receive_text()

            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue

            if isinstance(data, dict) and data.get("type") == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))

    except asyncio.TimeoutError:
        await websocket.close(code=4401, reason="Authentication timeout")
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("WebSocket connection error")
        try:
            await websocket.close(code=1011, reason="Connection error")
        except Exception:
            pass
    finally:
        if authenticated_user_id:
            broadcaster.disconnect_ws(websocket)


DEMO_USER_IDS = {"usr-9021", "usr-9022"}
DEMO_USER_EMAILS = {
    "rajesh.sharma@lumensystems.in",
    "priya.patel@solartekindia.com",
}


def is_production() -> bool:
    return os.getenv("APP_ENV", "development").strip().lower() == "production"


def is_demo_user(user: Dict[str, Any]) -> bool:
    return (
        user.get("id") in DEMO_USER_IDS
        or user.get("email", "").strip().lower() in DEMO_USER_EMAILS
    )



# Persistent, multi-worker-safe password-reset rate limiting.
RESET_RATE_LIMIT_DB = os.path.join(STORAGE_DIR, "password_reset_rate_limits.sqlite3")
RESET_RATE_WINDOW_SECONDS = 15 * 60
RESET_EMAIL_LIMIT = 3
RESET_IP_LIMIT = 10


def _reset_rate_identifier(category: str, value: str) -> str:
    message = f"{category}:{value}".encode("utf-8")
    return hmac.new(
        get_jwt_secret().encode("utf-8"),
        message,
        hashlib.sha256
    ).hexdigest()


def allow_password_reset_request(email: str, client_ip: str) -> bool:
    email_key = _reset_rate_identifier("email", email.strip().lower())
    ip_key = _reset_rate_identifier("ip", client_ip.strip())

    if get_database_url():
        try:
            with get_db() as pg_session:
                return PostgresRepository.check_and_record_rate_limit_tx(
                    pg_session,
                    scope="password_reset",
                    keys_with_limits=[
                        (email_key, RESET_EMAIL_LIMIT),
                        (ip_key, RESET_IP_LIMIT),
                    ],
                    window_seconds=RESET_RATE_WINDOW_SECONDS,
                )
        except Exception:
            logger.exception("PostgreSQL password-reset rate limiter failed.")
            return False

    connection = None

    try:
        now = time.time()
        cutoff = now - RESET_RATE_WINDOW_SECONDS

        connection = sqlite3.connect(RESET_RATE_LIMIT_DB, timeout=10)
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("BEGIN IMMEDIATE")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS reset_rate_events (
                identifier TEXT NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_reset_rate_identifier_time
            ON reset_rate_events(identifier, created_at)
        """)

        connection.execute(
            "DELETE FROM reset_rate_events WHERE created_at <= ?",
            (cutoff,)
        )

        email_count = connection.execute(
            "SELECT COUNT(*) FROM reset_rate_events "
            "WHERE identifier = ? AND created_at > ?",
            (email_key, cutoff)
        ).fetchone()[0]

        ip_count = connection.execute(
            "SELECT COUNT(*) FROM reset_rate_events "
            "WHERE identifier = ? AND created_at > ?",
            (ip_key, cutoff)
        ).fetchone()[0]

        if email_count >= RESET_EMAIL_LIMIT or ip_count >= RESET_IP_LIMIT:
            connection.rollback()
            return False

        connection.executemany(
            "INSERT INTO reset_rate_events(identifier, created_at) VALUES (?, ?)",
            [(email_key, now), (ip_key, now)]
        )
        connection.commit()
        return True

    except Exception:
        if connection is not None:
            try:
                connection.rollback()
            except sqlite3.Error:
                pass

        logger.exception("Password-reset rate limiter failed.")
        return False

    finally:
        if connection is not None:
            connection.close()


@app.post("/api/auth/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, request: Request):
    generic_response = {
        "message": "If an account exists for this email, password reset instructions will be sent."
    }

    email = payload.email.strip().lower()
    if not email or len(email) > 254:
        return generic_response

    # Apply limits before checking whether the email exists.
    client_ip = (
        request.headers.get("x-real-ip")
        or (request.client.host if request.client else "unknown")
    ).strip()

    if not allow_password_reset_request(email, client_ip):
        return generic_response

    user = next(
        (u for u in users_db.values()
         if u.get("email", "").strip().lower() == email),
        None
    )

    if not user or (is_production() and is_demo_user(user)):
        return generic_response

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)

    # Remove expired tokens and older tokens for this user.
    password_reset_tokens_copy = {
        key: value for key, value in password_reset_tokens.items()
        if value.get("expiresAt", "") > datetime.now(timezone.utc).isoformat()
        and value.get("userId") != user["id"]
    }

    password_reset_tokens_copy[token_hash] = {
        "userId": user["id"],
        "expiresAt": expires_at.isoformat()
    }

    try:
        if get_database_url():
            if not check_db_health().get("connected"):
                raise CriticalPersistenceError("PostgreSQL database is unavailable; refusing fallback write.")
            with get_db() as pg_session:
                if pg_session.get(PgUser, user["id"]) is not None:
                    PostgresRepository.create_password_reset_token_tx(
                        pg_session,
                        token_hash=token_hash,
                        user_id=user["id"],
                        expires_at=expires_at,
                    )

        save_reset_tokens(password_reset_tokens_copy)
        password_reset_tokens.clear()
        password_reset_tokens.update(password_reset_tokens_copy)

        frontend_url = os.getenv("FRONTEND_URL", "").strip().rstrip("/")
        is_local_http = frontend_url.startswith(("http://localhost", "http://127.0.0.1"))
        if not (frontend_url.startswith("https://") or is_local_http):
            raise RuntimeError("A valid HTTPS (or local http://localhost) FRONTEND_URL is required.")

        reset_url = (
            f"{frontend_url}/reset-password?token={quote(raw_token)}"
        )
        send_password_reset_email(email, reset_url)
        logger.info("Password-reset email accepted by SMTP server.")

    except CriticalPersistenceError:
        raise
    except Exception:
        logger.exception("Password-reset email could not be delivered.")
        password_reset_tokens.pop(token_hash, None)
        try:
            save_reset_tokens(password_reset_tokens)
        except Exception:
            logger.exception("Could not clean up failed password-reset token.")

    return generic_response


@app.post("/api/auth/reset-password")
def reset_password(payload: ResetPasswordRequest):
    new_password = payload.newPassword or ""

    if len(new_password) < 8 or len(new_password) > 128:
        raise HTTPException(
            status_code=400,
            detail="Password must contain between 8 and 128 characters."
        )

    raw_token = payload.token.strip()
    if not raw_token or len(raw_token) > 256:
        raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    token_record = password_reset_tokens.get(token_hash)
    reset_owner_id: Optional[str] = None
    if get_database_url():
        try:
            with get_db() as lookup_session:
                reset_row = lookup_session.get(PasswordResetToken, token_hash)
                if reset_row:
                    reset_owner_id = reset_row.user_id
        except Exception:
            logger.exception("Could not inspect password reset ownership.")
            raise critical_persistence_error()
    if reset_owner_id is None and token_record:
        reset_owner_id = token_record.get("userId")

    pending_recovery_hashes: Optional[List[str]] = None
    if reset_owner_id:
        reset_owner = users_db.get(reset_owner_id)
        if reset_owner:
            try:
                with get_rls_db(reset_owner_id, normalize_role(reset_owner)) as security_session:
                    security_record = security_session.get(AccountSecurity, reset_owner_id)
                    if security_record and security_record.totp_enabled and security_record.totp_secret_enc:
                        supplied_code = (payload.verificationCode or "").strip()
                        if not supplied_code:
                            raise HTTPException(status_code=401, detail="Two-step verification is enabled. Enter an authenticator or recovery code to reset your password.")
                        secret = decrypt_totp_secret(security_record.totp_secret_enc)
                        verified = verify_totp(secret, supplied_code)
                        if not verified:
                            verified, remaining_codes = consume_recovery_code(supplied_code, security_record.recovery_codes_json or [])
                            if verified:
                                pending_recovery_hashes = remaining_codes
                        if not verified:
                            raise HTTPException(status_code=401, detail="Authenticator or recovery code is incorrect.")
            except HTTPException:
                raise
            except Exception:
                logger.exception("Password-reset MFA verification failed for %s.", reset_owner_id)
                raise critical_persistence_error()

    pg_user_id: Optional[str] = None
    if get_database_url():
        if not check_db_health().get("connected"):
            raise critical_persistence_error()
        try:
            with get_db() as pg_session:
                pg_user_id = PostgresRepository.consume_password_reset_token_tx(
                    pg_session, token_hash=token_hash
                )
                if pg_user_id is None and pg_session.get(PasswordResetToken, token_hash) is not None:
                    raise HTTPException(status_code=400, detail="Invalid or expired reset link.")
        except HTTPException:
            raise
        except Exception:
            logger.exception("Atomic PostgreSQL password-reset token consumption failed.")
            raise critical_persistence_error()

    if pg_user_id is not None:
        user_id = pg_user_id
        password_reset_tokens.pop(token_hash, None)
        try:
            save_reset_tokens(password_reset_tokens)
        except Exception:
            logger.warning("Could not sync legacy reset-token file after PG atomic consume.")
    else:
        if not token_record:
            raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

        try:
            expires_at = datetime.fromisoformat(token_record["expiresAt"])
        except (KeyError, TypeError, ValueError):
            password_reset_tokens.pop(token_hash, None)
            save_reset_tokens(password_reset_tokens)
            raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

        if expires_at <= datetime.now(timezone.utc):
            password_reset_tokens.pop(token_hash, None)
            save_reset_tokens(password_reset_tokens)
            raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

        user_id = token_record.get("userId")
        if registration_store.is_user_deleted(user_id):
            password_reset_tokens.pop(token_hash, None)
            save_reset_tokens(password_reset_tokens)
            raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

        # Persist token consumption first, so a failed database write cannot
        # leave a usable reset link behind.
        password_reset_tokens.pop(token_hash, None)
        try:
            save_reset_tokens(password_reset_tokens)
        except Exception:
            password_reset_tokens[token_hash] = token_record
            logger.exception("Could not consume password-reset token.")
            raise critical_persistence_error()

    if registration_store.is_user_deleted(user_id):
        raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

    user = users_db.get(user_id)
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired reset link.")

    old_password_hash = user.get("passwordHash")
    old_sessions = dict(sessions_db)
    new_pw_hash = hash_password(new_password)
    user["passwordHash"] = new_pw_hash

    # Invalidate all existing login sessions for this user.
    for session_id, session_user_id in list(sessions_db.items()):
        if session_user_id == user_id:
            sessions_db.pop(session_id, None)

    try:
        if get_database_url():
            with get_rls_db(user_id, normalize_role(user)) as pg_session:
                pg_user = pg_session.get(PgUser, user_id)
                if pg_user is not None:
                    pg_user.password_hash = new_pw_hash
                    pg_user.version += 1
                    if pending_recovery_hashes is not None:
                        security_record = pg_session.get(AccountSecurity, user_id)
                        if security_record is not None:
                            security_record.recovery_codes_json = pending_recovery_hashes
                    pg_session.execute(
                        sa_update(PgUserSession)
                        .where(PgUserSession.user_id == user_id, PgUserSession.revoked == False)
                        .values(revoked=True)
                    )
        save_state_strict()
    except CriticalPersistenceError:
        if old_password_hash is None:
            user.pop("passwordHash", None)
        else:
            user["passwordHash"] = old_password_hash
        sessions_db.clear()
        sessions_db.update(old_sessions)
        raise critical_persistence_error()
    except Exception:
        # Restore in-memory state and make a best-effort restoration of the
        # reset token, allowing the user to request another attempt.
        if old_password_hash is None:
            user.pop("passwordHash", None)
        else:
            user["passwordHash"] = old_password_hash

        sessions_db.clear()
        sessions_db.update(old_sessions)

        if token_record is not None:
            password_reset_tokens[token_hash] = token_record
            try:
                save_reset_tokens(password_reset_tokens)
            except Exception:
                logger.exception("Could not restore password-reset token after save failure.")

        logger.exception("Password reset could not be persisted.")
        raise critical_persistence_error()

    return {"message": "Password reset successfully. Please log in again."}


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, response: Response):
    if payload.isWhatsAppLogin:
        raise HTTPException(
            status_code=403,
            detail="WhatsApp login is disabled until identity verification is implemented."
        )

    client_ip = _get_client_ip(request)
    email = (payload.email or "").strip().lower()

    if not _login_rate_limiter.allow(f"ip:{client_ip}", 30, 60) or not _login_rate_limiter.allow(f"ip_email:{client_ip}:{email}", 10, 60):
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts. Please wait a minute and try again.",
            headers={"Retry-After": "60"},
        )

    if get_database_url():
        try:
            with get_db() as pg_session:
                pg_session.execute(sa_text("SELECT 1"))
        except Exception:
            logger.error("Database unavailable during login attempt.")
            raise HTTPException(
                status_code=503,
                detail="Service temporarily unavailable. Please try again later.",
            )

    if _failed_login_tracker.count(f"fail:{email}", 900) >= 5:
        _record_audit_log(
            actor={"id": "anonymous", "email": email, "role": "anonymous"},
            action="suspicious_login_detected",
            target_type="user",
            target_id=email,
            outcome="denied",
            details={"reason": "brute_force_lockout", "ip": client_ip},
        )
        save_state()
        raise HTTPException(
            status_code=429,
            detail="Too many failed login attempts. Account temporarily locked for 15 minutes.",
            headers={"Retry-After": "900"},
        )

    user = next(
        (u for u in users_db.values()
         if u.get("email", "").strip().lower() == email),
        None
    )

    if not user:
        pending_reg = registration_store.get_pending_by_email(email)
        if pending_reg and payload.password and verify_password(payload.password, pending_reg["password_hash"]):
            raise HTTPException(
                status_code=403,
                detail="Account verification incomplete. Complete both Email and WhatsApp verification before signing in.",
            )

    if not user or (is_production() and is_demo_user(user)) or registration_store.is_user_deleted(user.get("id")):
        fail_count = _failed_login_tracker.record(f"fail:{email}", 900)
        _record_audit_log(
            actor={"id": "anonymous", "email": email, "role": "anonymous"},
            action="suspicious_login_detected" if fail_count >= 5 else "login_failed",
            target_type="user",
            target_id=email,
            outcome="failure",
            details={"reason": "unknown_or_deleted", "ip": client_ip, "recentFailures": fail_count},
        )
        save_state()
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    account_status = (user.get("accountStatus") or "active").strip().lower()
    if account_status == "deleting":
        fail_count = _failed_login_tracker.record(f"fail:{email}", 900)
        save_state()
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    if account_status == "suspended":
        _record_audit_log(
            actor=user,
            action="login_blocked_suspended",
            target_type="user",
            target_id=user.get("id", email),
            outcome="denied",
            details={"reason": user.get("suspensionReason") or "Account suspended", "ip": client_ip},
        )
        save_state()
        raise HTTPException(
            status_code=403,
            detail="Your account has been suspended. Contact an administrator."
        )

    if account_status in {"deactivated", "disabled"} or user.get("isActive") is False:
        _record_audit_log(
            actor=user,
            action="login_blocked_deactivated",
            target_type="user",
            target_id=user.get("id", email),
            outcome="denied",
            details={"reason": "Account deactivated", "ip": client_ip},
        )
        save_state()
        raise HTTPException(
            status_code=403,
            detail="Your account has been deactivated. Contact an administrator."
        )

    if account_status == "pending_verification" or user.get("emailVerified") is False or user.get("whatsappVerified") is False:
        raise HTTPException(
            status_code=403,
            detail="Account verification incomplete. Complete both Email and WhatsApp verification before signing in."
        )

    password = payload.password or ""
    password_hash = user.get("passwordHash", "")

    if not password or not password_hash or not verify_password(password, password_hash):
        fail_count = _failed_login_tracker.record(f"fail:{email}", 900)
        if fail_count >= 5:
            logger.warning("Suspicious login activity detected for %s from IP %s (%s failures)", email, client_ip, fail_count)
        _record_audit_log(
            actor=user,
            action="suspicious_login_detected" if fail_count >= 5 else "login_failed",
            target_type="user",
            target_id=user.get("id", email),
            outcome="failure",
            details={"reason": "invalid_password", "ip": client_ip, "recentFailures": fail_count},
        )
        save_state()
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    # Step-up verification: every unrecognised browser must prove account control.
    # Accounts with TOTP enabled use their authenticator; otherwise email OTP is used.
    if get_database_url():
        if not _is_trusted_device(user, request):
            challenge_type = "email"
            try:
                with get_rls_db(str(user["id"]), normalize_role(user)) as pg_session:
                    account_security = pg_session.get(AccountSecurity, str(user["id"]))
                    if account_security and account_security.totp_enabled:
                        challenge_type = "totp"
            except Exception:
                logger.exception("Could not inspect MFA configuration for user %s.", user["id"])
                raise HTTPException(status_code=503, detail="Unable to verify account security settings. Please try again.")
            _record_audit_log(
                actor=user,
                action="new_device_login_challenge",
                target_type="user",
                target_id=user["id"],
                outcome="success",
                details={"ip": client_ip, "device": _device_label(request.headers.get("user-agent", ""))},
                request=request,
            )
            return _create_login_challenge(user, request, response, challenge_type)

    # Upgrade old SHA-256 hashes to Argon2 after successful verification.
    if is_legacy_password_hash(password_hash):
        user["passwordHash"] = hash_password(password)

    _failed_login_tracker.reset(f"fail:{email}")
    prev_ip = user.get("lastLoginIp")
    if prev_ip and prev_ip != client_ip:
        _record_audit_log(
            actor=user,
            action="new_ip_login_alert",
            target_type="user",
            target_id=user["id"],
            outcome="success",
            details={"previousIp": prev_ip, "newIp": client_ip},
        )
    user["lastLoginIp"] = client_ip
    user["lastActivityAt"] = datetime.now(timezone.utc).isoformat()
    token, session_id = create_access_token(user["id"])
    sessions_db[session_id] = user["id"]
    _record_audit_log(
        actor=user,
        action="login_success",
        target_type="session",
        target_id=session_id,
        outcome="success",
        details={"ip": client_ip},
    )
    try:
        save_state()
    except Exception:
        sessions_db.pop(session_id, None)
        logger.error("Failed to persist login session to database.")
        raise HTTPException(
            status_code=503,
            detail="Service temporarily unavailable. Please try again later.",
        )
    recognised_device = _remember_and_bind_login_device(user, request, response, session_id)
    if not recognised_device:
        _record_audit_log(
            actor=user,
            action="new_device_login",
            target_type="user",
            target_id=user["id"],
            outcome="success",
            details={"ip": client_ip, "device": _device_label(request.headers.get("user-agent", ""))},
            request=request,
        )
    _set_auth_cookies(response, request, token)

    return {"user": sanitize_user(user), "token": token}


class RegisterInitiateRequest(BaseModel):
    fullName: str
    companyName: str
    email: str
    phoneNumber: str
    password: str


class RegisterSessionRequest(BaseModel):
    registrationId: str
    registrationToken: str


class RegisterVerifyOTPRequest(BaseModel):
    registrationId: str
    registrationToken: str
    otp: str


class RegisterUpdateContactRequest(BaseModel):
    registrationId: str
    registrationToken: str
    email: Optional[str] = None
    phoneNumber: Optional[str] = None


def _require_valid_registration_session(registration_id: str, registration_token: str) -> None:
    if not verify_registration_token(registration_token, registration_id):
        raise HTTPException(
            status_code=403,
            detail="Invalid or unauthorized registration session token."
        )


@app.post("/api/auth/register")
async def register(payload: RegisterRequest):
    raise HTTPException(
        status_code=400,
        detail="Direct registration without verification is disabled. Complete Email and WhatsApp OTP verification via /api/auth/register/initiate."
    )


@app.post("/api/auth/register/initiate")
def register_initiate(payload: RegisterInitiateRequest):
    try:
        email = normalize_email(payload.email)
        e164_phone = normalize_e164_phone(payload.phoneNumber)
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except WhatsAppLinkingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    existing_user = next(
        (u for u in users_db.values() if u.get("email", "").strip().lower() == email),
        None,
    )
    if existing_user and not registration_store.is_user_deleted(existing_user.get("id")):
        raise HTTPException(
            status_code=409,
            detail="An account with this email address already exists. Please sign in or use password recovery."
        )

    existing_wa = whatsapp_link_store.get_active_link_by_phone(e164_phone)
    if existing_wa:
        if not _is_whatsapp_owner_active(existing_wa.get("user_id")):
            whatsapp_link_store.release_if_owner_inactive(e164_phone, _is_whatsapp_owner_active)
            existing_wa = None
    if existing_wa:
        raise HTTPException(
            status_code=409,
            detail="This WhatsApp number is already linked to an active ISense account."
        )

    try:
        return registration_store.initiate_registration(
            full_name=payload.fullName,
            company_name=payload.companyName,
            raw_email=email,
            raw_phone=e164_phone,
            password=payload.password,
        )
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@app.get("/api/auth/register/status")
def register_status(registrationId: str = Query(...), registrationToken: str = Query(...)):
    _require_valid_registration_session(registrationId, registrationToken)
    try:
        return registration_store.get_status(registrationId)
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@app.post("/api/auth/register/update-contact")
def register_update_contact(payload: RegisterUpdateContactRequest):
    _require_valid_registration_session(payload.registrationId, payload.registrationToken)
    if payload.email is not None:
        try:
            norm_e = normalize_email(payload.email)
        except RegistrationError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
        if any(u.get("email", "").strip().lower() == norm_e for u in users_db.values()):
            raise HTTPException(status_code=409, detail="An account with this email address already exists.")
    if payload.phoneNumber is not None:
        try:
            norm_p = normalize_e164_phone(payload.phoneNumber)
        except WhatsAppLinkingError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
        if whatsapp_link_store.get_active_link_by_phone(norm_p):
            raise HTTPException(status_code=409, detail="This WhatsApp number is already linked to an active ISense account.")

    try:
        return registration_store.update_contact_before_verification(
            registration_id=payload.registrationId,
            new_email=payload.email,
            new_phone=payload.phoneNumber,
        )
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except WhatsAppLinkingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@app.post("/api/auth/register/email/request-otp")
def register_email_request_otp(payload: RegisterSessionRequest):
    _require_valid_registration_session(payload.registrationId, payload.registrationToken)
    try:
        status_info = registration_store.get_status(payload.registrationId)
        issued = registration_store.issue_otp(payload.registrationId, "EMAIL_VERIFICATION")
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    try:
        send_registration_email_otp(
            recipient=issued["target"],
            otp=issued["otp"],
            full_name=status_info.get("fullName", "Manufacturer"),
        )
    except smtplib.SMTPAuthenticationError as smtp_err:
        registration_store.rollback_otp(issued["challengeId"], issued["issuedAt"])
        logger.error("SMTP authentication/IP authorization rejected (code=%s).", getattr(smtp_err, "smtp_code", "unknown"))
        raise HTTPException(
            status_code=502,
            detail="Email provider authentication or IP authorization failed. Check SMTP credentials/allowlist and retry."
        )
    except (smtplib.SMTPConnectError, TimeoutError, OSError):
        registration_store.rollback_otp(issued["challengeId"], issued["issuedAt"])
        logger.error("Unable to connect to SMTP server.")
        raise HTTPException(
            status_code=502,
            detail="Unable to connect to email provider. Check SMTP host/port and network connectivity."
        )
    except smtplib.SMTPException as smtp_err:
        registration_store.rollback_otp(issued["challengeId"], issued["issuedAt"])
        logger.error("Email provider rejected message (%s).", type(smtp_err).__name__)
        raise HTTPException(
            status_code=502,
            detail="Email provider rejected the verification email. Check sender/recipient configuration and retry."
        )
    except Exception:
        registration_store.rollback_otp(issued["challengeId"], issued["issuedAt"])
        logger.error("Failed to send registration email OTP via SMTP.")
        raise HTTPException(
            status_code=502,
            detail="Unable to send email verification code. Check email provider configuration and retry."
        )

    return {
        "status": "pending",
        "maskedEmail": issued["maskedTarget"],
        "expiresInSeconds": issued["expiresInSeconds"],
        "cooldownSeconds": issued["cooldownSeconds"],
        "message": f"Email verification code sent to {issued['maskedTarget']}."
    }


@app.post("/api/auth/register/email/verify")
def register_email_verify(payload: RegisterVerifyOTPRequest):
    _require_valid_registration_session(payload.registrationId, payload.registrationToken)
    try:
        return registration_store.verify_otp(payload.registrationId, "EMAIL_VERIFICATION", payload.otp)
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@app.post("/api/auth/register/whatsapp/request-otp")
async def register_whatsapp_request_otp(payload: RegisterSessionRequest):
    _require_valid_registration_session(payload.registrationId, payload.registrationToken)
    config = WhatsAppConfig.from_env()
    if not config.is_configured():
        raise HTTPException(
            status_code=503,
            detail="WhatsApp Business messaging provider is not configured."
        )

    try:
        issued = registration_store.issue_otp(payload.registrationId, "WHATSAPP_VERIFICATION")
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    wa_recipient = issued["target"].lstrip("+")
    otp_message = (
        f"ISense Registration Verification Code: {issued['otp']}\n\n"
        "Enter this 6-digit code on the ISense registration page to verify your WhatsApp number. "
        "This code expires in 10 minutes. Do not share it with anyone."
    )
    try:
        send_res = await whatsapp_client.send_raw_text(wa_recipient, otp_message)
        if isinstance(send_res, dict) and (not send_res.get("success", True) or send_res.get("error")):
            registration_store.rollback_otp(issued["challengeId"], issued["issuedAt"])
            raise HTTPException(
                status_code=502,
                detail="Failed to deliver WhatsApp verification code. Please check your number and retry."
            )
    except HTTPException:
        raise
    except Exception:
        registration_store.rollback_otp(issued["challengeId"], issued["issuedAt"])
        raise HTTPException(
            status_code=502,
            detail="Unable to reach WhatsApp Business provider to send verification code."
        )

    provider_msg_id = send_res.get("message_id") if isinstance(send_res, dict) else None
    return {
        "status": "pending",
        "maskedPhone": issued["maskedTarget"],
        "expiresInSeconds": issued["expiresInSeconds"],
        "cooldownSeconds": issued["cooldownSeconds"],
        "providerAccepted": True,
        "providerMessageId": provider_msg_id,
        "message": f"WhatsApp verification code accepted by provider for {issued['maskedTarget']}."
    }


@app.post("/api/auth/register/whatsapp/verify")
def register_whatsapp_verify(payload: RegisterVerifyOTPRequest):
    _require_valid_registration_session(payload.registrationId, payload.registrationToken)
    try:
        return registration_store.verify_otp(payload.registrationId, "WHATSAPP_VERIFICATION", payload.otp)
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@app.post("/api/auth/register/complete")
async def register_complete(
    payload: RegisterSessionRequest,
    request: Request,
    response: Response,
):
    _require_valid_registration_session(payload.registrationId, payload.registrationToken)
    try:
        pending = registration_store.claim_for_completion(payload.registrationId)
    except RegistrationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    email = pending["email"]
    e164_phone = pending["normalised_phone_number"]

    # Double-check uniqueness before creating active user
    if any(u.get("email", "").strip().lower() == email for u in users_db.values()):
        registration_store.reopen_pending_on_failure(payload.registrationId)
        raise HTTPException(status_code=409, detail="An account with this email address already exists.")

    existing_wa = whatsapp_link_store.get_active_link_by_phone(e164_phone)
    if existing_wa:
        if not _is_whatsapp_owner_active(existing_wa.get("user_id")):
            whatsapp_link_store.release_if_owner_inactive(e164_phone, _is_whatsapp_owner_active)
        else:
            registration_store.reopen_pending_on_failure(payload.registrationId)
            raise HTTPException(status_code=409, detail="This WhatsApp number is already linked to an active account.")

    new_user = {
        "id": f"usr-{uuid.uuid4().hex[:6]}",
        "fullName": pending["full_name"],
        "email": email,
        "passwordHash": pending["password_hash"],
        "phone": e164_phone,
        "userType": "Manufacturer",
        "organisation": pending["company_name"],
        "emailVerified": True,
        "whatsappVerified": True,
        "accountStatus": "active",
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }

    wa_linked = False
    created_session_id: Optional[str] = None
    try:
        users_db[new_user["id"]] = new_user
        save_state_strict()
        whatsapp_link_store.link_verified_user_atomic(new_user["id"], e164_phone)
        wa_linked = True
        token, session_id = create_access_token(new_user["id"])
        created_session_id = session_id
        sessions_db[session_id] = new_user["id"]
        save_state_strict()
        _remember_and_bind_login_device(new_user, request, response, session_id)
        registration_store.mark_completed(payload.registrationId)
    except WhatsAppLinkingError as e:
        users_db.pop(new_user["id"], None)
        if created_session_id:
            sessions_db.pop(created_session_id, None)
        if wa_linked:
            whatsapp_link_store.unlink_user(new_user["id"])
        try:
            save_state_strict()
        except Exception:
            pass
        registration_store.reopen_pending_on_failure(payload.registrationId)
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception:
        users_db.pop(new_user["id"], None)
        if created_session_id:
            sessions_db.pop(created_session_id, None)
        if wa_linked:
            whatsapp_link_store.unlink_user(new_user["id"])
        try:
            save_state_strict()
        except Exception:
            pass
        registration_store.reopen_pending_on_failure(payload.registrationId)
        logger.exception("Failed to persist completed registration; compensated WhatsApp link and user state.")
        raise HTTPException(
            status_code=500,
            detail="Unable to activate account due to a storage error. Please retry."
        )

    await broadcaster.broadcast("user_registered", {"user": sanitize_user(new_user)})
    return {"user": sanitize_user(new_user), "token": token}


class DeleteAccountRequest(BaseModel):
    password: str
    confirmation: str


def _is_whatsapp_owner_active(user_id: Optional[str]) -> bool:
    if not user_id or user_id not in users_db:
        return False
    if registration_store.is_user_deleted(user_id):
        return False
    st = (users_db[user_id].get("accountStatus") or "active").strip().lower()
    return st != "deleting"


def _purge_user_sessions(user_id: str) -> None:
    stale_sids = [sid for sid, uid in sessions_db.items() if uid == user_id]
    for sid in stale_sids:
        sessions_db.pop(sid, None)


def _delete_app_upload_files(app_ids: set[str], user_docs: List[Dict[str, Any]]) -> None:
    upload_root = os.path.realpath(APPLICANT_UPLOADS_DIR)
    for doc in user_docs:
        sp = doc.get("storagePath") or doc.get("filePath")
        if sp:
            real_p = os.path.realpath(sp)
            if real_p.startswith(upload_root + os.sep) and os.path.isfile(real_p):
                try:
                    os.remove(real_p)
                except OSError:
                    pass
    for aid in app_ids:
        app_dir = os.path.realpath(os.path.join(APPLICANT_UPLOADS_DIR, str(aid)))
        if app_dir.startswith(upload_root + os.sep) and os.path.isdir(app_dir):
            try:
                import shutil
                shutil.rmtree(app_dir, ignore_errors=True)
            except OSError:
                pass


def _execute_account_deletion(
    user_id: str,
    email: Optional[str],
    phone_number: Optional[str],
    deletion_id: Optional[str] = None,
) -> None:
    if not deletion_id:
        deletion_id = registration_store.begin_account_deletion(user_id, email, phone_number)

    # 1. Tombstone user & immediately revoke all active sessions
    if user_id in users_db:
        users_db[user_id]["accountStatus"] = "deleting"
    _purge_user_sessions(user_id)
    try:
        save_state_strict()
    except Exception:
        logger.error("JSON persistence failed during tombstone step; keeping in-memory revocation.")
        raise

    # 2. Disconnect WhatsApp & purge WhatsApp links / OTPs / questionnaire sessions
    wa_phone = None
    try:
        wa_phone = whatsapp_link_store.delete_user_data(user_id)
    except Exception:
        logger.error("WhatsApp store unavailable during deletion cleanup; tombstone remains active.")
    effective_phone = wa_phone or phone_number
    if effective_phone:
        wa_digits = re.sub(r"[^0-9]", "", str(effective_phone))
        try:
            if hasattr(whatsapp_product_questionnaire, "clear_session"):
                whatsapp_product_questionnaire.clear_session(wa_digits)
        except Exception:
            pass

    # 3. Purge pending registrations, OTP challenges, and rate limits
    try:
        registration_store.delete_user_registration_data(email, effective_phone)
    except Exception:
        logger.error("Registration store cleanup error; tombstone remains active.")

    # 4. Delete user-specific chat/conversation history
    try:
        conversation_store.delete_by_user(user_id)
    except Exception:
        logger.warning("Conversation cleanup encountered an error during account deletion.")

    # 5. Purge password reset tokens
    norm_email = (email or "").strip().lower()
    stale_reset_tokens = [
        tok for tok, meta in password_reset_tokens.items()
        if meta.get("userId") == user_id or (norm_email and (meta.get("email") or "").strip().lower() == norm_email)
    ]
    if stale_reset_tokens:
        for tok in stale_reset_tokens:
            password_reset_tokens.pop(tok, None)
        try:
            save_reset_tokens(password_reset_tokens)
        except Exception:
            pass

    # 6. Delete user-owned applications, requirements, documents, physical uploads, and activities
    user_app_ids = {
        a.get("id") for a in applications_db
        if isinstance(a, dict) and a.get("userId") == user_id and a.get("id")
    }
    user_docs = [
        d for d in documents_db
        if isinstance(d, dict) and (d.get("userId") == user_id or d.get("applicationId") in user_app_ids)
    ]
    try:
        _delete_app_upload_files(user_app_ids, user_docs)
    except Exception:
        logger.warning("Uploaded file deletion encountered an error; continuing record purge.")

    documents_db[:] = [
        d for d in documents_db
        if not (isinstance(d, dict) and (d.get("userId") == user_id or d.get("applicationId") in user_app_ids))
    ]
    for aid in user_app_ids:
        requirements_db.pop(aid, None)
        application_revisions_db.pop(aid, None)
        ai_research_history_db.pop(aid, None)
    activities_db[:] = [
        act for act in activities_db
        if not (isinstance(act, dict) and (act.get("userId") == user_id or act.get("applicationId") in user_app_ids))
    ]
    applications_db[:] = [
        a for a in applications_db
        if not (isinstance(a, dict) and a.get("userId") == user_id)
    ]
    _purge_user_sessions(user_id)
    users_db.pop(user_id, None)
    save_state_strict()
    if get_database_url():
        try:
            with get_db() as pg_session:
                for aid in user_app_ids:
                    pg_session.execute(sa_text("DELETE FROM application_documents WHERE application_id = :aid"), {"aid": aid})
                    pg_session.execute(sa_text("DELETE FROM application_requirements WHERE application_id = :aid"), {"aid": aid})
                    pg_session.execute(sa_text("DELETE FROM application_activities WHERE application_id = :aid"), {"aid": aid})
                    pg_session.execute(sa_text("DELETE FROM application_revisions WHERE application_id = :aid"), {"aid": aid})
                    pg_session.execute(sa_text("DELETE FROM application_ai_research_history WHERE application_id = :aid"), {"aid": aid})
                    pg_session.execute(sa_text("DELETE FROM reviewer_assignments WHERE application_id = :aid"), {"aid": aid})
                pg_session.execute(sa_text("DELETE FROM applications WHERE user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM push_subscriptions WHERE user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM notification_deliveries WHERE recipient_user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM user_notifications WHERE recipient_user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM password_reset_tokens WHERE user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM organisation_memberships WHERE user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM user_sessions WHERE user_id = :uid"), {"uid": user_id})
                pg_session.execute(sa_text("DELETE FROM users WHERE id = :uid"), {"uid": user_id})
        except Exception:
            logger.exception("PostgreSQL user purge encountered an error during account deletion for %s", user_id)

    # 7. Mark deletion completed & anonymise PII in deletion journal
    try:
        registration_store.complete_account_deletion(deletion_id)
    except Exception:
        logger.warning("Could not finalize deletion journal status; tombstone remains active.")


def recover_interrupted_deletions() -> int:
    """Resume any account deletions interrupted by a crash, or purge restored backup users with active tombstones."""
    count = 0
    seen_uids: set[str] = set()
    for item in registration_store.get_interrupted_deletions():
        uid = item["user_id"]
        seen_uids.add(uid)
        try:
            _execute_account_deletion(
                user_id=uid,
                email=item.get("email"),
                phone_number=item.get("phone_number"),
                deletion_id=item["deletion_id"],
            )
            count += 1
        except Exception:
            logger.error("Failed to recover interrupted deletion for user.")
    for uid, u in list(users_db.items()):
        if uid in seen_uids:
            continue
        if isinstance(u, dict) and (u.get("accountStatus") == "deleting" or registration_store.is_user_deleted(uid)):
            try:
                _execute_account_deletion(
                    user_id=uid,
                    email=u.get("email"),
                    phone_number=u.get("phone"),
                )
                count += 1
            except Exception:
                logger.error("Failed to purge tombstoned user during startup recovery.")
    return count


recover_interrupted_deletions()


@app.delete("/api/auth/account")
def delete_authenticated_account(
    payload: DeleteAccountRequest,
    request: Request,
    response: Response,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    if (payload.confirmation or "").strip() != "DELETE":
        raise HTTPException(
            status_code=400,
            detail="Type DELETE exactly to confirm account deletion."
        )

    password_hash = current_user.get("passwordHash", "")
    if not payload.password or not password_hash or not verify_password(payload.password, password_hash):
        raise HTTPException(status_code=401, detail="Incorrect current password.")

    try:
        _record_audit_log(
            actor=current_user,
            action="account_deletion_requested",
            target_type="user",
            target_id=current_user["id"],
            outcome="success",
            request=request,
        )
        _execute_account_deletion(
            user_id=current_user["id"],
            email=current_user.get("email"),
            phone_number=current_user.get("phone"),
        )
        audit_store.pseudonymise_actor(current_user["id"])
        _record_audit_log(
            actor={"id": current_user["id"], "email": "Deleted User", "role": "manufacturer"},
            action="account_deletion_completed",
            target_type="user",
            target_id=current_user["id"],
            outcome="success",
            request=request,
        )
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Account access has been revoked, but active storage cleanup could not complete. It will complete automatically on recovery."
        )

    _clear_auth_cookies(response, request)
    return {
        "status": "deleted",
        "message": "Your ISense account has been deleted from active storage and all active sessions have been revoked.",
    }


@app.get("/api/auth/me")
def get_current_user(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication session expired or invalid."
        )
    return sanitize_user(current_user)


@app.post("/api/auth/logout")
def logout(
    request: Request,
    response: Response,
    authorization: Optional[str] = Header(None)
):
    token = ""
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    elif request and request.cookies.get("isense_session"):
        token = request.cookies.get("isense_session", "").strip()
    if token:
        claims = decode_access_token(token)
        if claims:
            uid = sessions_db.pop(claims.get("jti"), None)
            actor_user = users_db.get(uid) if uid else None
            _record_audit_log(
                actor=actor_user or {"id": uid or "unknown", "role": "unknown"},
                action="logout",
                target_type="session",
                target_id=str(claims.get("jti") or "session"),
                outcome="success",
                request=request,
            )
            save_state()
    _clear_auth_cookies(response, request)
    return {"message": "Logged out"}


class UpdateUserProfileSettingsRequest(BaseModel):
    fullName: Optional[str] = None
    organisation: Optional[str] = None
    applicantCountry: Optional[str] = None
    countryOfManufacture: Optional[str] = None
    factoryLocation: Optional[str] = None
    email: Optional[str] = None
    expectedVersion: Optional[int] = None


class VerifySettingsEmailRequest(BaseModel):
    otp: str


class UpdateUserPreferencesRequest(BaseModel):
    notifications: Optional[Dict[str, bool]] = None
    preferences: Optional[Dict[str, str]] = None
    expectedVersion: Optional[int] = None


class ChangePasswordRequest(BaseModel):
    currentPassword: str
    newPassword: str
    revokeOtherSessions: bool = True


class SupportTicketRequest(BaseModel):
    subject: str
    category: str = "general"
    description: str


def _build_user_settings_payload(user: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    wa_state = whatsapp_link_store.get_user_status(uid) if uid else {}
    notif = normalize_notification_preferences(user.get("notificationPreferences"))
    prefs = dict(user.get("uiPreferences") or {})
    active_sessions = sum(1 for v in sessions_db.values() if v == uid)
    return {
        "settingsVersion": int(user.get("settingsVersion", 1)),
        "profile": {
            "fullName": user.get("fullName", ""),
            "organisation": user.get("organisation", ""),
            "email": user.get("email", ""),
            "emailVerified": bool(user.get("emailVerified", True)) and not bool(user.get("pendingEmail")),
            "pendingEmail": user.get("pendingEmail"),
            "phone": wa_state.get("maskedPhone") or user.get("phone"),
            "whatsappVerified": bool(wa_state.get("verified") or user.get("whatsappVerified", False)),
            "applicantCountry": user.get("applicantCountry") or "India",
            "countryOfManufacture": user.get("countryOfManufacture") or "India",
            "factoryLocation": user.get("factoryLocation") or "",
            "userType": user.get("userType", "Manufacturer"),
            "role": user.get("role", "manufacturer"),
            "requiresApplicationReview": bool(user.get("requiresApplicationReview", False)),
        },
        "notifications": notif,
        "notificationCapabilities": get_channel_capabilities(),
        "preferences": {
            "language": prefs.get("language") or "English (en-IN)",
            "timezone": prefs.get("timezone") or "Asia/Kolkata",
            "dateFormat": prefs.get("dateFormat") or "DD/MM/YYYY",
            "appearance": prefs.get("appearance") or "light",
        },
        "security": {
            "emailVerified": bool(user.get("emailVerified", True)),
            "whatsappVerified": bool(wa_state.get("verified") or user.get("whatsappVerified", False)),
            "activeSessionsCount": max(1, active_sessions),
            "lastPasswordChangedAt": user.get("lastPasswordChangedAt"),
        },
    }


@app.get("/api/settings")
def get_user_settings(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return _build_user_settings_payload(current_user)


@app.patch("/api/settings/profile")
def update_user_profile_settings(
    payload: UpdateUserProfileSettingsRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    uid = current_user.get("id")
    with state_lock:
        current_ver = int(current_user.get("settingsVersion", 1))
        if payload.expectedVersion is not None and payload.expectedVersion != current_ver:
            raise HTTPException(
                status_code=409,
                detail=f"Settings version conflict: expected {payload.expectedVersion}, current is {current_ver}.",
            )

        company_changed = False
        email_verification_sent = False

        if payload.fullName is not None:
            fn = payload.fullName.strip()
            if len(fn) < 2 or len(fn) > 120:
                raise HTTPException(status_code=422, detail="Full name must be between 2 and 120 characters.")
            current_user["fullName"] = fn

        if payload.organisation is not None:
            org = payload.organisation.strip()
            if len(org) < 2 or len(org) > 160:
                raise HTTPException(status_code=422, detail="Company/manufacturer name must be between 2 and 160 characters.")
            if org != (current_user.get("organisation") or ""):
                company_changed = True
            current_user["organisation"] = org

        if payload.applicantCountry is not None:
            current_user["applicantCountry"] = payload.applicantCountry.strip()[:80] or "India"

        if payload.countryOfManufacture is not None:
            com = payload.countryOfManufacture.strip()[:80] or "India"
            if com != (current_user.get("countryOfManufacture") or "India"):
                company_changed = True
            current_user["countryOfManufacture"] = com

        if payload.factoryLocation is not None:
            fac = payload.factoryLocation.strip()[:200]
            if fac != (current_user.get("factoryLocation") or ""):
                company_changed = True
            current_user["factoryLocation"] = fac

        if company_changed:
            current_user["requiresApplicationReview"] = True
            current_user["companyDetailsUpdatedAt"] = datetime.now(timezone.utc).isoformat()

        if payload.email is not None:
            try:
                new_email = normalize_email(payload.email)
            except RegistrationError as e:
                raise HTTPException(status_code=e.status_code, detail=e.message)
            cur_email = (current_user.get("email") or "").strip().lower()
            if new_email != cur_email:
                if any(
                    u.get("id") != uid and (u.get("email") or "").strip().lower() == new_email
                    for u in users_db.values()
                ):
                    raise HTTPException(status_code=409, detail="An account with this email address already exists.")
                existing_chal = current_user.get("pendingEmailChallenge") or {}
                last_sent = float(existing_chal.get("lastSentAt", 0))
                if existing_chal.get("targetEmail") == new_email and (time.time() - last_sent) < 60:
                    raise HTTPException(status_code=429, detail="Please wait 60 seconds before requesting another verification code.")
                otp = f"{secrets.randbelow(900000) + 100000}"
                salt = secrets.token_hex(16)
                otp_hash = hashlib.pbkdf2_hmac("sha256", otp.encode("utf-8"), bytes.fromhex(salt), 100_000).hex()
                try:
                    send_email_otp(
                        recipient=new_email,
                        otp=otp,
                        purpose="EMAIL_VERIFICATION",
                        full_name=current_user.get("fullName"),
                    )
                except Exception:
                    raise HTTPException(status_code=502, detail="Unable to send verification code to the new email address.")
                current_user["pendingEmail"] = new_email
                current_user["pendingEmailChallenge"] = {
                    "targetEmail": new_email,
                    "otpHash": f"{salt}${otp_hash}",
                    "expiresAt": time.time() + OTP_TTL_SECONDS,
                    "lastSentAt": time.time(),
                    "attempts": 0,
                }
                email_verification_sent = True

        current_user["settingsVersion"] = current_ver + 1
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="settings_profile_updated",
        target_type="user",
        target_id=uid,
        outcome="success",
        details={"companyChanged": company_changed, "emailVerificationSent": email_verification_sent},
        request=request,
    )
    res = _build_user_settings_payload(current_user)
    res["emailVerificationSent"] = email_verification_sent
    return res


@app.post("/api/settings/email/verify")
def verify_settings_email_otp(
    payload: VerifySettingsEmailRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    clean_otp = re.sub(r"\s+", "", (payload.otp or "").strip())
    if not re.match(r"^\d{6}$", clean_otp):
        raise HTTPException(status_code=422, detail="Enter the 6-digit verification code.")

    with state_lock:
        chal = current_user.get("pendingEmailChallenge")
        if not chal:
            raise HTTPException(status_code=400, detail="No pending email verification found.")
        if time.time() > float(chal.get("expiresAt", 0)):
            current_user.pop("pendingEmailChallenge", None)
            save_state_strict()
            raise HTTPException(status_code=400, detail="Verification code has expired.")
        attempts = int(chal.get("attempts", 0))
        if attempts >= 5:
            current_user.pop("pendingEmailChallenge", None)
            save_state_strict()
            raise HTTPException(status_code=429, detail="Maximum verification attempts exceeded.")

        salt_hex, expected_hex = chal["otpHash"].split("$", 1)
        cand_hex = hashlib.pbkdf2_hmac("sha256", clean_otp.encode("utf-8"), bytes.fromhex(salt_hex), 100_000).hex()
        if not hmac.compare_digest(cand_hex, expected_hex):
            chal["attempts"] = attempts + 1
            save_state_strict()
            raise HTTPException(status_code=400, detail="Invalid verification code.")

        new_email = chal["targetEmail"]
        current_user["email"] = new_email
        current_user["emailVerified"] = True
        current_user.pop("pendingEmail", None)
        current_user.pop("pendingEmailChallenge", None)
        current_user["settingsVersion"] = int(current_user.get("settingsVersion", 1)) + 1
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="settings_email_verified",
        target_type="user",
        target_id=current_user.get("id"),
        outcome="success",
        request=request,
    )
    return _build_user_settings_payload(current_user)


@app.patch("/api/settings/preferences")
def update_user_preferences(
    payload: UpdateUserPreferencesRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    allowed_languages = {"English (en-IN)", "Hindi (hi-IN)", "Tamil (ta-IN)", "Telugu (te-IN)"}
    allowed_date_formats = {"DD/MM/YYYY", "YYYY-MM-DD", "MM/DD/YYYY"}
    allowed_appearances = {"light", "dark", "system"}

    with state_lock:
        current_ver = int(current_user.get("settingsVersion", 1))
        if payload.expectedVersion is not None and payload.expectedVersion != current_ver:
            raise HTTPException(
                status_code=409,
                detail=f"Settings version conflict: expected {payload.expectedVersion}, current is {current_ver}.",
            )

        if payload.notifications is not None:
            notif = normalize_notification_preferences(current_user.get("notificationPreferences"))
            for key in (
                "inAppNotifications",
                "emailNotifications",
                "whatsappNotifications",
                "whatsappOptIn",
                "desktopNotifications",
                "criticalNotifications",
                "importantNotifications",
                "routineNotifications",
                "applicationStatusUpdates",
                "documentValidationUpdates",
                "regulatoryNotifications",
            ):
                if key in payload.notifications:
                    notif[key] = bool(payload.notifications[key])
            notif["securityAlerts"] = True  # Essential security notifications cannot be disabled
            current_user["notificationPreferences"] = notif

        if payload.preferences is not None:
            prefs = dict(current_user.get("uiPreferences") or {})
            if "language" in payload.preferences:
                lang = str(payload.preferences["language"]).strip()
                if lang not in allowed_languages:
                    raise HTTPException(status_code=422, detail="Unsupported language selection.")
                prefs["language"] = lang
            if "timezone" in payload.preferences:
                tz = str(payload.preferences["timezone"]).strip()[:64]
                if not tz:
                    raise HTTPException(status_code=422, detail="Invalid timezone.")
                prefs["timezone"] = tz
            if "dateFormat" in payload.preferences:
                df = str(payload.preferences["dateFormat"]).strip()
                if df not in allowed_date_formats:
                    raise HTTPException(status_code=422, detail="Unsupported date format.")
                prefs["dateFormat"] = df
            if "appearance" in payload.preferences:
                ap = str(payload.preferences["appearance"]).strip().lower()
                if ap not in allowed_appearances:
                    raise HTTPException(status_code=422, detail="Unsupported appearance mode.")
                prefs["appearance"] = ap
            current_user["uiPreferences"] = prefs

        current_user["settingsVersion"] = current_ver + 1
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="settings_preferences_updated",
        target_type="user",
        target_id=current_user.get("id"),
        outcome="success",
        request=request,
    )
    return _build_user_settings_payload(current_user)


@app.post("/api/settings/change-password")
def change_user_password(
    payload: ChangePasswordRequest,
    request: Request,
    authorization: Optional[str] = Header(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not verify_password(payload.currentPassword, current_user.get("passwordHash", "")):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    if len(payload.newPassword or "") < 8 or len(payload.newPassword or "") > 128:
        raise HTTPException(status_code=422, detail="New password must be between 8 and 128 characters.")
    if payload.newPassword == payload.currentPassword:
        raise HTTPException(status_code=422, detail="New password must be different from the current password.")

    uid = current_user.get("id")
    current_jti = None
    token = ""
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    elif request and request.cookies.get("isense_session"):
        token = request.cookies.get("isense_session", "").strip()
    if token:
        claims = decode_access_token(token)
        if claims:
            current_jti = claims.get("jti")

    with state_lock:
        prev_hash = current_user.get("passwordHash")
        prev_changed = current_user.get("lastPasswordChangedAt")
        prev_sessions = dict(sessions_db)
        current_user["passwordHash"] = hash_password(payload.newPassword)
        current_user["lastPasswordChangedAt"] = datetime.now(timezone.utc).isoformat()
        if payload.revokeOtherSessions:
            for jti_key in [k for k, v in sessions_db.items() if v == uid and k != current_jti]:
                sessions_db.pop(jti_key, None)
        try:
            _record_audit_log(
                actor=current_user,
                action="password_changed",
                target_type="user",
                target_id=uid,
                outcome="success",
                request=request,
            )
        except Exception:
            current_user["passwordHash"] = prev_hash
            if prev_changed is None:
                current_user.pop("lastPasswordChangedAt", None)
            else:
                current_user["lastPasswordChangedAt"] = prev_changed
            sessions_db.clear()
            sessions_db.update(prev_sessions)
            raise
        save_state_strict()

    return {"message": "Password updated successfully.", "lastPasswordChangedAt": current_user["lastPasswordChangedAt"]}


@app.post("/api/settings/logout-other-sessions")
def logout_other_sessions(
    request: Request,
    authorization: Optional[str] = Header(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    uid = current_user.get("id")
    current_jti = None
    token = ""
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    elif request and request.cookies.get("isense_session"):
        token = request.cookies.get("isense_session", "").strip()
    if token:
        claims = decode_access_token(token)
        if claims:
            current_jti = claims.get("jti")

    removed = 0
    with state_lock:
        for jti_key in [k for k, v in sessions_db.items() if v == uid and k != current_jti]:
            sessions_db.pop(jti_key, None)
            removed += 1
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="other_sessions_revoked",
        target_type="user",
        target_id=uid,
        outcome="success",
        details={"revokedCount": removed},
        request=request,
    )
    return {"message": f"Signed out of {removed} other session(s).", "revokedCount": removed}


_support_rate_limiter = _SlidingWindowRateLimiter()


@app.post("/api/support/ticket")
def submit_support_ticket(
    payload: SupportTicketRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    uid = current_user.get("id")
    if not _support_rate_limiter.allow(f"support:{uid}", limit=5, window_seconds=900):
        raise HTTPException(status_code=429, detail="Too many support requests. Please try again later.")

    import html as _html
    raw_subj = re.sub(r"[\x00-\x1f\x7f]", "", (payload.subject or "").strip())
    raw_desc = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", (payload.description or "").strip())
    if len(raw_subj) < 3 or len(raw_subj) > 150:
        raise HTTPException(status_code=422, detail="Subject must be between 3 and 150 characters.")
    if len(raw_desc) < 10 or len(raw_desc) > 2000:
        raise HTTPException(status_code=422, detail="Description must be between 10 and 2000 characters.")

    clean_cat = re.sub(r"[^a-zA-Z0-9_-]", "", (payload.category or "general").strip())[:40] or "general"
    ticket_id = f"SUP-{uuid.uuid4().hex[:6].upper()}"
    ticket_record = {
        "ticketId": ticket_id,
        "userId": uid,
        "category": clean_cat,
        "subject": _html.escape(raw_subj),
        "description": _html.escape(raw_desc),
        "status": "received",
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    with state_lock:
        user_tickets = list(current_user.get("supportTickets") or [])
        user_tickets.insert(0, ticket_record)
        current_user["supportTickets"] = user_tickets[:50]
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="support_ticket_submitted",
        target_type="support_ticket",
        target_id=ticket_id,
        outcome="success",
        details={"category": clean_cat},
        request=request,
    )
    return {
        "ticketId": ticket_id,
        "status": "received",
        "message": f"Support request {ticket_id} recorded. Our team will respond via your registered email.",
    }


@app.get("/api/support/tickets")
def list_my_support_tickets(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return list(current_user.get("supportTickets") or [])




@app.get("/api/applications")
def get_applications(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    user_id = current_user.get("id")

    return [
        application for application in applications_db
        if application.get("userId") == user_id
    ]


@app.get("/api/applications/{app_id}")
def get_application(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    return require_application_access(app_id, current_user, allow_assigned_reviewer=True, allow_admin=True)

   















   
















@app.get("/api/bis/detect")
def detect_standard_get(productName: str = Query(""), category: str = Query("")):
    """Intelligently detects unique Indian Standard for any product name and category."""
    return detect_bis_standard(productName, category)

@app.post("/api/bis/detect")
def detect_standard_post(payload: Dict[str, Any]):
    """Intelligently detects unique Indian Standard from JSON payload."""
    p_name = payload.get("productName", "")
    p_cat = payload.get("productCategory", "")
    return detect_bis_standard(p_name, p_cat)


from rag.product_autocomplete import ProductAutocompleteService

product_autocomplete_service = ProductAutocompleteService(rag_engine)


@app.get("/api/products/autocomplete")
def product_autocomplete(
    q: str = Query("", max_length=120),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    """Return intelligent product suggestions and contextual auto-fill metadata."""
    if not current_user or not current_user.get("id"):
        raise HTTPException(status_code=401, detail="Authentication required.")

    user_id = current_user["id"]
    if not product_autocomplete_service.check_rate_limit(user_id):
        raise HTTPException(status_code=429, detail="Too many autocomplete requests. Please slow down.")

    clean_q = (q or "").strip()
    if len(clean_q) < 2:
        return {"query": clean_q, "suggestions": []}

    cache_key = f"{user_id}:{clean_q.lower()}"
    cached = app_cache.get("autocomplete", cache_key)
    if cached is not None:
        return cached

    user_apps = [
        app for app in applications_db
        if app.get("userId") == user_id
    ]
    suggestions = product_autocomplete_service.suggest(
        query=clean_q,
        user_id=user_id,
        user_applications=user_apps,
    )
    result = {"query": clean_q, "suggestions": suggestions}
    app_cache.set("autocomplete", cache_key, result, ttl_seconds=60.0)
    return result

def _generate_unique_app_id() -> str:
    """Generate a globally unique, collision-resistant application ID."""
    existing_ids = {
        str(a.get("id")).upper()
        for a in applications_db
        if isinstance(a, dict) and a.get("id")
    }
    existing_ids.update(str(k).upper() for k in requirements_db.keys())
    existing_ids.update(
        str(d.get("applicationId")).upper()
        for d in documents_db
        if isinstance(d, dict) and d.get("applicationId")
    )
    while True:
        candidate = f"APP-{uuid.uuid4().hex[:8].upper()}"
        upload_path = os.path.join(APPLICANT_UPLOADS_DIR, candidate)
        if candidate not in existing_ids and not os.path.exists(upload_path):
            return candidate


def _build_regulatory_snapshot(
    *,
    standard_code: str,
    standard_title: str,
    certification_scheme: str,
    air_status: str,
    checklist_titles: List[str],
    previous_snapshot_id: Optional[str] = None,
    reason: str = "Initial application evaluation",
) -> Dict[str, Any]:
    scheme_lower = (certification_scheme or "").strip().lower()
    matched_scheme = next(
        (
            s for s in regulatory_schemes_db
            if scheme_lower and (
                scheme_lower == str(s.get("id", "")).lower()
                or scheme_lower == str(s.get("code", "")).lower()
                or scheme_lower in str(s.get("name", "")).lower()
            )
        ),
        None,
    )
    reg = getattr(rag_engine, "source_registry", None)
    source_versions: Dict[str, Any] = {}
    if reg and isinstance(getattr(reg, "data", None), dict):
        for sid, rec in (reg.data.get("sources") or {}).items():
            if isinstance(rec, dict):
                source_versions[sid] = {
                    "version": rec.get("version"),
                    "effectiveDate": rec.get("effective_date"),
                    "verificationStatus": rec.get("verification_status"),
                }
    return {
        "snapshotId": f"snap-{uuid.uuid4().hex[:8]}",
        "capturedAt": datetime.now(timezone.utc).isoformat(),
        "standardCode": standard_code,
        "standardTitle": standard_title,
        "certificationScheme": certification_scheme or "Under Determination",
        "schemeId": matched_scheme.get("id") if matched_scheme else None,
        "schemeVersion": matched_scheme.get("version") if matched_scheme else None,
        "sourceVersions": source_versions,
        "airStatus": air_status,
        "checklistTitles": list(checklist_titles),
        "previousSnapshotId": previous_snapshot_id,
        "reason": reason,
    }


@app.post("/api/applications")
async def create_application(
    payload: CreateAppRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required to create an application."
        )

    # Associate with authenticated user
    user_id = current_user.get("id")
    user_name = current_user.get("fullName") or (payload.applicantName or "Registered Applicant")
    user_email = current_user.get("email") or (payload.applicantEmail or "applicant@isense.gov.in")
    user_org = current_user.get("organisation") or (payload.manufacturer or "Applicant Enterprise")

    # Intelligently detect true Indian Standard based on product details
    detected = detect_bis_standard(payload.productName, payload.productCategory)

    if payload.standardCode and payload.standardCode.strip() and payload.standardCode != "Under Determination":
        assigned_code = payload.standardCode.strip()
        assigned_title = payload.standardTitle or detected.get("standard_title", "Custom Standard")
    elif detected.get("is_supported", True) and detected.get("standard_code") != "No Verified Standard Identified":
        assigned_code = detected["standard_code"]
        assigned_title = detected["standard_title"]
    else:
        assigned_code = "Under Determination"
        assigned_title = "Standard applicability under verification"

    checklist_items = detected.get("checklist", [
        f"Laboratory Safety Test Report ({assigned_code})",
        "Factory Quality Assurance Plan (QAP)"
    ])

    with state_lock:
        new_id = _generate_unique_app_id()
        req_list = [
            {
                "id": f"req-{new_id}-1",
                "applicationId": new_id,
                "title": "Product Technical Data Sheet",
                "description": f"Operating ratings and technical drawings for {payload.productName}.",
                "status": "pending",
                "documentStatus": "NOT UPLOADED",
                "verificationStatus": "NOT UPLOADED",
                "source": f"Configured BIS Knowledge Base — {detected.get('division', 'Technical Division')}",
                "sectionRef": "Section 1.1"
            },
            {
                "id": f"req-{new_id}-2",
                "applicationId": new_id,
                "title": "Manufacturer Incorporation & License",
                "description": "Valid factory license, GSTIN, and manufacturing site address proof.",
                "status": "pending",
                "documentStatus": "NOT UPLOADED",
                "verificationStatus": "NOT UPLOADED",
                "source": "Configured BIS Knowledge Base Guidelines",
                "sectionRef": "Section 2.1"
            }
        ]

        for idx, item in enumerate(checklist_items):
            if item in ("Product Technical Data Sheet", "Manufacturer Incorporation & License"):
                continue
            req_list.append({
                "id": f"req-{new_id}-{len(req_list)+1}",
                "applicationId": new_id,
                "title": item,
                "description": f"Mandatory compliance prerequisite under {assigned_code}.",
                "status": "pending",
                "documentStatus": "NOT UPLOADED",
                "verificationStatus": "NOT UPLOADED",
                "source": f"{assigned_code} — {detected.get('scheme', 'Compliance Order')}",
                "sectionRef": f"Clause {idx+3}.0"
            })

        country_mfg = (payload.countryOfManufacture or payload.countryOfOrigin or "").strip()
        is_foreign_mfg = bool(country_mfg and country_mfg.lower() not in {"india", "in"})
        scheme_val = (payload.certificationScheme or detected.get("scheme") or "").strip()
        if payload.airRequired is True:
            air_status = "REQUIRED"
        elif payload.airRequired is False:
            air_status = "NOT_REQUIRED"
        elif is_foreign_mfg and any(k in scheme_val.lower() for k in ("fmcs", "crs", "scheme ii", "foreign")):
            air_status = "APPLICABLE_VERIFY_SCHEME"
        elif is_foreign_mfg:
            air_status = "DETERMINE_BY_SCHEME"
        else:
            air_status = "NOT_APPLICABLE_DOMESTIC"

        if air_status in {"REQUIRED", "APPLICABLE_VERIFY_SCHEME"}:
            req_list.append({
                "id": f"req-{new_id}-{len(req_list)+1}",
                "applicationId": new_id,
                "title": "Authorised Indian Representative (AIR) & Foreign Applicant Verification",
                "description": (
                    f"Verify whether an Authorised Indian Representative (AIR) is required for {country_mfg} "
                    f"manufacturer under scheme '{scheme_val or 'Under Determination'}'."
                ),
                "status": "pending",
                "documentStatus": "NOT UPLOADED",
                "verificationStatus": "NOT UPLOADED",
                "source": "Configured BIS Knowledge Base — Foreign Manufacturer Scheme Verification",
                "sectionRef": "Foreign Applicant Compliance",
            })

        new_app = {
            "id": new_id,
            "userId": user_id,
            "productName": payload.productName,
            "productCategory": payload.productCategory,
            "manufacturer": payload.manufacturer or user_org,
            "modelNumber": payload.modelNumber,
            "standards": payload.standards or ([assigned_code] if assigned_code != "Under Determination" else []),
            "countryOfOrigin": payload.countryOfOrigin,
            "countryOfManufacture": country_mfg or payload.countryOfOrigin,
            "applicantLegalEntity": payload.applicantLegalEntity or payload.manufacturer or user_org,
            "applicantCountry": payload.applicantCountry or country_mfg or payload.countryOfOrigin,
            "factoryLocation": payload.factoryLocation,
            "certificationScheme": scheme_val or "Under Determination",
            "airRequired": payload.airRequired,
            "regulatoryProfile": {
                "applicantLegalEntity": payload.applicantLegalEntity or payload.manufacturer or user_org,
                "applicantCountry": payload.applicantCountry or country_mfg or payload.countryOfOrigin,
                "manufacturer": payload.manufacturer or user_org,
                "countryOfManufacture": country_mfg or payload.countryOfOrigin,
                "factoryLocation": payload.factoryLocation,
                "certificationScheme": scheme_val or "Under Determination",
                "airApplicability": air_status,
                "qcoApplicability": "UNVERIFIED_REQUIRES_OFFICIAL_CHECK",
            },
            "description": payload.description,
            "applicantName": user_name,
            "applicantEmail": user_email,
            "status": "Documents Pending",
            "progress": 0,
            "currentStage": "Requirement Checklist & Documentation",
            "standardCode": assigned_code,
            "standardTitle": assigned_title,
            "totalDocuments": len(req_list),
            "completedDocuments": 0,
            "createdAt": datetime.utcnow().isoformat(),
            "updatedAt": datetime.utcnow().isoformat(),
            "version": 1,
            "aiResearchStatus": "not_run",
            "requirementsStatus": "current",
            "requirementsCount": {"total": len(req_list), "completed": 0},
        }
        initial_snapshot = _build_regulatory_snapshot(
            standard_code=assigned_code,
            standard_title=assigned_title,
            certification_scheme=scheme_val or "Under Determination",
            air_status=air_status,
            checklist_titles=[r["title"] for r in req_list],
        )
        new_app["regulatorySnapshot"] = initial_snapshot
        new_app["evaluationHistory"] = [dict(initial_snapshot)]
        act = {
            "id": f"act-{uuid.uuid4().hex[:6]}",
            "applicationId": new_id,
            "title": "Application Created",
            "description": f"Created new BIS assistance record for {payload.productName}.",
            "timestamp": "Just now",
            "type": "status_change",
            "actor": user_name
        }

        applications_db.insert(0, new_app)
        requirements_db[new_id] = req_list
        activities_db.insert(0, act)
        try:
            save_state_strict()
        except Exception:
            applications_db[:] = [a for a in applications_db if a.get("id") != new_id]
            requirements_db.pop(new_id, None)
            activities_db[:] = [x for x in activities_db if x.get("id") != act["id"]]
            logger.exception("Failed to persist newly created application.")
            raise HTTPException(
                status_code=500,
                detail="Application could not be saved. Please try again."
            )

    app_cache.invalidate_prefix("autocomplete", f"{user_id}:")
    _record_audit_log(
        actor=current_user,
        action="application_created",
        target_type="application",
        target_id=new_id,
        outcome="success",
        details={"standardCode": new_app.get("standardCode")},
    )
    await broadcaster.broadcast("application_created", {
        "application": new_app,
        "activity": act
    })

    return new_app


class UpdateAppRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(..., ge=1)
    productName: Optional[str] = None
    productCategory: Optional[str] = None
    manufacturer: Optional[str] = None
    countryOfOrigin: Optional[str] = None
    description: Optional[str] = None
    standardCode: Optional[str] = None
    standardTitle: Optional[str] = None
    changeReason: Optional[str] = None


AI_RELEVANT_FIELDS = {"productName", "productCategory", "description", "standardCode"}
REQ_RELEVANT_FIELDS = {"productName", "productCategory", "standardCode"}
DOC_IMPACT_FIELDS = {"productName", "description", "standardCode"}
EDITABLE_APP_FIELDS = {
    "productName": (1, 120, True),
    "productCategory": (1, 100, True),
    "manufacturer": (0, 150, False),
    "countryOfOrigin": (1, 100, True),
    "description": (1, 2000, True),
    "standardCode": (0, 100, False),
    "standardTitle": (0, 250, False),
}


@app.patch("/api/applications/{app_id}")
async def update_application(
    app_id: str,
    payload: UpdateAppRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]
    user_id = current_user["id"]
    actor_name = current_user.get("fullName") or "Manufacturer"

    # Validate editable field values
    updates: Dict[str, str] = {}
    raw_dict = payload.model_dump(exclude_unset=True)
    for field, (min_len, max_len, required_non_empty) in EDITABLE_APP_FIELDS.items():
        if field not in raw_dict:
            continue
        val = (raw_dict[field] or "").strip()
        if required_non_empty and len(val) < min_len:
            raise HTTPException(status_code=422, detail=f"{field} cannot be empty.")
        if len(val) > max_len:
            raise HTTPException(status_code=422, detail=f"{field} exceeds maximum length of {max_len} characters.")
        updates[field] = val

    change_reason = (payload.changeReason or "").strip()[:300]

    with state_lock:
        current_version = int(target_app.get("version") or 1)
        if payload.version != current_version:
            raise HTTPException(
                status_code=409,
                detail=f"Application version conflict: expected version {current_version}, received {payload.version}. Reload the application and retry.",
            )

        changed_fields: Dict[str, Dict[str, Any]] = {}
        for field, new_val in updates.items():
            old_val = str(target_app.get(field) or "")
            if old_val != new_val:
                changed_fields[field] = {"previous": old_val, "new": new_val}

        if not changed_fields:
            return target_app

        # Snapshot for rollback on persistence failure
        prev_app = dict(target_app)
        prev_revs = list(application_revisions_db.get(actual_app_id, []))
        prev_reqs = [dict(r) for r in requirements_db.get(actual_app_id, [])]
        prev_docs = [dict(d) for d in documents_db if d.get("applicationId") == actual_app_id]
        prev_research = [dict(r) for r in ai_research_history_db.get(actual_app_id, [])]
        prev_acts_len = len(activities_db)

        now_iso = datetime.now(timezone.utc).isoformat()
        new_version = current_version + 1
        new_activities: List[Dict[str, Any]] = []

        for field, diff in changed_fields.items():
            target_app[field] = diff["new"]
        target_app["version"] = new_version
        target_app["updatedAt"] = now_iso

        changed_names = set(changed_fields.keys())
        ai_invalidated = bool(changed_names & AI_RELEVANT_FIELDS)
        reqs_invalidated = bool(changed_names & REQ_RELEVANT_FIELDS)
        docs_flagged = bool(changed_names & DOC_IMPACT_FIELDS)

        if ai_invalidated:
            target_app["aiResearchStatus"] = "outdated"
            for r_rec in ai_research_history_db.get(actual_app_id, []):
                r_rec["isOutdated"] = True

        if reqs_invalidated:
            target_app["requirementsStatus"] = "refresh_required"
            for req in requirements_db.get(actual_app_id, []):
                req["isOutdated"] = True
                req["outdatedReason"] = f"Product/standard changed in v{new_version}; review or regenerate requirements."

        flagged_doc_count = 0
        if docs_flagged:
            for doc in documents_db:
                if (
                    isinstance(doc, dict)
                    and doc.get("applicationId") == actual_app_id
                    and doc.get("status") != "Replaced"
                ):
                    doc["needsReReview"] = True
                    doc["reReviewReason"] = f"Application updated to v{new_version} ({', '.join(sorted(changed_names & DOC_IMPACT_FIELDS))})."
                    flagged_doc_count += 1

        revision = {
            "id": f"rev-{uuid.uuid4().hex[:8]}",
            "applicationId": actual_app_id,
            "version": new_version,
            "userId": user_id,
            "actorName": actor_name,
            "timestamp": now_iso,
            "changedFields": list(changed_fields.keys()),
            "changes": changed_fields,
            "changeReason": change_reason or None,
            "impacts": {
                "aiResearchInvalidated": ai_invalidated,
                "requirementsInvalidated": reqs_invalidated,
                "documentsFlaggedForReReview": flagged_doc_count,
            },
        }
        application_revisions_db.setdefault(actual_app_id, []).insert(0, revision)

        def _mk_act(title: str, desc: str, act_type: str = "status_change") -> Dict[str, Any]:
            return {
                "id": f"act-{uuid.uuid4().hex[:6]}",
                "applicationId": actual_app_id,
                "userId": user_id,
                "title": title,
                "description": desc,
                "timestamp": now_iso,
                "type": act_type,
                "actor": actor_name,
            }

        new_activities.append(_mk_act(
            f"Application Edited (v{new_version})",
            f"Updated {', '.join(sorted(changed_names))}" + (f" — {change_reason}" if change_reason else ""),
        ))
        if "standardCode" in changed_fields:
            new_activities.append(_mk_act(
                "BIS Standard Changed",
                f"Changed from {changed_fields['standardCode']['previous'] or 'None'} to {changed_fields['standardCode']['new'] or 'None'}.",
            ))
        if ai_invalidated:
            new_activities.append(_mk_act("AI Research Invalidated", f"Existing research marked outdated at v{new_version}.", "ai_query"))
        if reqs_invalidated:
            new_activities.append(_mk_act("Requirements Invalidated", f"Requirements marked for review/regeneration at v{new_version}."))
        if flagged_doc_count > 0:
            new_activities.append(_mk_act("Documents Flagged for Re-review", f"{flagged_doc_count} uploaded document(s) flagged for re-review after v{new_version} edit."))
        new_activities.append(_mk_act("Version Created", f"Recorded immutable revision v{new_version}."))

        for a in reversed(new_activities):
            activities_db.insert(0, a)

        try:
            recalculate_app(actual_app_id)
            save_state_strict()
        except Exception:
            target_app.clear()
            target_app.update(prev_app)
            application_revisions_db[actual_app_id] = prev_revs
            requirements_db[actual_app_id] = prev_reqs
            for d in documents_db:
                if d.get("applicationId") == actual_app_id:
                    orig_d = next((od for od in prev_docs if od.get("id") == d.get("id")), None)
                    if orig_d:
                        d.clear()
                        d.update(orig_d)
            ai_research_history_db[actual_app_id] = prev_research
            del activities_db[: len(activities_db) - prev_acts_len]
            logger.exception("Failed to persist application edit; rolled back state.")
            raise HTTPException(status_code=500, detail="Unable to save application changes. Please retry.")

    app_cache.invalidate_prefix("autocomplete", f"{user_id}:")
    _record_audit_log(
        actor=current_user,
        action="application_edited",
        target_type="application",
        target_id=actual_app_id,
        outcome="success",
        details={"changedFields": changed_fields, "version": new_version},
    )
    await broadcaster.broadcast("application_updated", {"application": target_app, "version": new_version})
    return target_app


@app.get("/api/applications/{app_id}/revisions")
def get_application_revisions(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    target_app = require_application_access(app_id, current_user)
    return application_revisions_db.get(target_app["id"], [])


@app.get("/api/applications/{app_id}/research")
def get_application_research(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    target_app = require_application_access(app_id, current_user)
    return {
        "aiResearchStatus": target_app.get("aiResearchStatus", "not_run"),
        "currentVersion": int(target_app.get("version") or 1),
        "history": ai_research_history_db.get(target_app["id"], []),
    }


@app.post("/api/applications/{app_id}/research/refresh")
async def refresh_application_research(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]
    user_id = current_user["id"]
    actor_name = current_user.get("fullName") or "Manufacturer"
    app_version = int(target_app.get("version") or 1)

    query = (
        f"Perform an evidence-grounded BIS regulatory applicability review for:\n"
        f"Product: {target_app.get('productName')}\n"
        f"Category: {target_app.get('productCategory')}\n"
        f"Description: {target_app.get('description')}\n"
        f"Selected Standard: {target_app.get('standardCode') or 'Under Determination'}\n"
        f"Distinguish confirmed regulatory requirements from preliminary recommendations and cite sources."
    )
    try:
        rag_res = rag_engine.answer_query(query, application_context=target_app)
    except Exception:
        logger.exception("AI research refresh failed; retaining prior research.")
        raise HTTPException(
            status_code=502,
            detail="AI research refresh failed. Previous research has been retained.",
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    research_record = {
        "id": f"res-{uuid.uuid4().hex[:8]}",
        "applicationId": actual_app_id,
        "applicationVersion": app_version,
        "createdAt": now_iso,
        "triggeredBy": user_id,
        "isOutdated": False,
        "productName": target_app.get("productName"),
        "standardCode": target_app.get("standardCode"),
        "content": rag_res.get("content", ""),
        "sources": rag_res.get("sources", []),
        "confidence": rag_res.get("confidence", 0.0),
        "insufficientEvidence": bool(rag_res.get("insufficient_evidence", False)),
        "warnings": rag_res.get("warnings", []),
        "classification": "AI-Assisted Guidance (not an official BIS determination)",
    }

    with state_lock:
        for prev in ai_research_history_db.get(actual_app_id, []):
            prev["isOutdated"] = True
        ai_research_history_db.setdefault(actual_app_id, []).insert(0, research_record)
        target_app["aiResearchStatus"] = "current"
        target_app["updatedAt"] = now_iso
        activities_db.insert(0, {
            "id": f"act-{uuid.uuid4().hex[:6]}",
            "applicationId": actual_app_id,
            "userId": user_id,
            "title": f"AI Research Refreshed (v{app_version})",
            "description": f"Generated updated RAG-grounded research for {target_app.get('productName')} at v{app_version}.",
            "timestamp": now_iso,
            "type": "ai_query",
            "actor": actor_name,
        })
        save_state_strict()

    return {
        "aiResearchStatus": "current",
        "latest": research_record,
        "history": ai_research_history_db.get(actual_app_id, []),
    }


@app.post("/api/applications/{app_id}/requirements/regenerate")
async def regenerate_application_requirements(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]
    user_id = current_user["id"]
    actor_name = current_user.get("fullName") or "Manufacturer"
    app_version = int(target_app.get("version") or 1)

    detected = detect_bis_standard(
        target_app.get("productName", ""),
        target_app.get("productCategory", ""),
    )
    assigned_code = target_app.get("standardCode") or "Under Determination"
    checklist_items = detected.get("checklist", [
        f"Laboratory Safety Test Report ({assigned_code})",
        "Factory Quality Assurance Plan (QAP)",
    ])

    now_iso = datetime.now(timezone.utc).isoformat()
    with state_lock:
        existing_reqs = list(requirements_db.get(actual_app_id, []))
        retained_reqs: List[Dict[str, Any]] = []
        existing_titles: set[str] = set()

        for req in existing_reqs:
            title_norm = (req.get("title") or "").strip().lower()
            has_doc = bool(req.get("documentId")) or req.get("documentStatus") in {"UPLOADED", "UNDER REVIEW", "VERIFIED", "REJECTED"}
            if has_doc or req.get("status") == "completed":
                # Never silently delete completed or document-linked requirements
                req["isOutdated"] = False
                req["reviewedAtVersion"] = app_version
                retained_reqs.append(req)
                existing_titles.add(title_norm)
            elif title_norm in {"product technical data sheet", "manufacturer incorporation & license"} or any(
                title_norm == c.strip().lower() for c in checklist_items
            ):
                req["isOutdated"] = False
                req["generatedAtVersion"] = app_version
                retained_reqs.append(req)
                existing_titles.add(title_norm)
            else:
                # Preserve prior requirement as superseded history rather than deleting
                req["isOutdated"] = True
                req["supersededByVersion"] = app_version
                retained_reqs.append(req)

        # Ensure core + standard-specific requirements exist for current version
        candidate_defs = [
            (
                "Product Technical Data Sheet",
                f"Operating ratings and technical drawings for {target_app.get('productName')}.",
                f"Configured BIS Knowledge Base — {detected.get('division', 'Technical Division')}",
                "Section 1.1",
            ),
            (
                "Manufacturer Incorporation & License",
                "Valid factory license, GSTIN, and manufacturing site address proof.",
                "Configured BIS Knowledge Base Guidelines",
                "Section 2.1",
            ),
        ]
        for idx, item in enumerate(checklist_items):
            if item.strip().lower() in {"product technical data sheet", "manufacturer incorporation & license"}:
                continue
            candidate_defs.append((
                item,
                f"Compliance prerequisite under {assigned_code}.",
                f"{assigned_code} — {detected.get('scheme', 'Compliance Order')}",
                f"Clause {idx+3}.0",
            ))

        for title, desc, src, sec in candidate_defs:
            if title.strip().lower() not in existing_titles:
                retained_reqs.append({
                    "id": f"req-{actual_app_id}-v{app_version}-{len(retained_reqs)+1}",
                    "applicationId": actual_app_id,
                    "title": title,
                    "description": desc,
                    "status": "pending",
                    "documentStatus": "NOT UPLOADED",
                    "verificationStatus": "NOT UPLOADED",
                    "source": src,
                    "rationale": f"Generated for {target_app.get('productName')} ({assigned_code}) at v{app_version}.",
                    "generatedAtVersion": app_version,
                    "isOutdated": False,
                    "sectionRef": sec,
                })

        requirements_db[actual_app_id] = retained_reqs
        target_app["requirementsStatus"] = "current"
        target_app["updatedAt"] = now_iso
        recalculate_app(actual_app_id)
        activities_db.insert(0, {
            "id": f"act-{uuid.uuid4().hex[:6]}",
            "applicationId": actual_app_id,
            "userId": user_id,
            "title": f"Requirements Regenerated (v{app_version})",
            "description": f"Synchronized {len(retained_reqs)} requirement record(s) for {assigned_code} at v{app_version}.",
            "timestamp": now_iso,
            "type": "status_change",
            "actor": actor_name,
        })
        save_state_strict()

    return _sync_application_requirements(actual_app_id, user_id)


@app.get("/api/applications/{app_id}/requirements")
def get_requirements(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    target_app = require_application_access(app_id, current_user)
    return _sync_application_requirements(target_app["id"], current_user.get("id"))


@app.patch("/api/applications/{app_id}/requirements/{req_id}")
async def update_requirement(
    app_id: str,
    req_id: str,
    status: str = "completed",
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]

    reqs = _sync_application_requirements(actual_app_id, current_user.get("id"))

    for requirement in reqs:
        if requirement.get("id") == req_id:
            if status == "completed" and requirement.get("documentStatus") != "VERIFIED":
                raise HTTPException(
                    status_code=400,
                    detail="Cannot mark requirement completed without an uploaded and verified document."
                )
            with state_lock:
                save_state_strict()

            await broadcaster.broadcast(
                "requirement_updated",
                {
                    "applicationId": actual_app_id,
                    "requirement": requirement
                }
            )
            return requirement

    raise HTTPException(
        status_code=404,
        detail="Requirement not found."
    )































@app.get("/api/applications/{app_id}/documents")
@app.get("/api/documents")
def get_documents(
    app_id: Optional[str] = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    if app_id:
        target_app = require_application_access(app_id, current_user, allow_assigned_reviewer=True, allow_admin=True)
        actual_app_id = target_app["id"].lower()

        return [
            document for document in documents_db
            if document.get("applicationId", "").lower() == actual_app_id
        ]

    user_id = current_user.get("id")

    allowed_app_ids = {
        application["id"].lower()
        for application in applications_db
        if application.get("userId") == user_id
    }

    return [
        document for document in documents_db
        if document.get("applicationId", "").lower() in allowed_app_ids
    ]










        
    user_id = current_user.get("id")
    user_email = current_user.get("email", "").lower()
    is_admin = _is_admin(current_user) or current_user.get("userType") in ["Admin", "Auditor", "Inspector"]

    if is_admin:
        allowed_app_ids = {a["id"].lower() for a in applications_db}
    else:
        allowed_app_ids = {
            a["id"].lower() for a in applications_db
            if (a.get("userId") == user_id) or (a.get("applicantEmail", "").lower() == user_email)
        }

    if app_id:
        if app_id.lower() not in allowed_app_ids:
            return []
        return [d for d in documents_db if d.get("applicationId", "").lower() == app_id.lower()]
    return [d for d in documents_db if d.get("applicationId", "").lower() in allowed_app_ids]

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".webm"}
@app.get("/api/documents/{doc_id}/download")
async def download_document(
    doc_id: str,
    inline: bool = Query(False),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    target = next(
        (doc for doc in documents_db if doc.get("id") == doc_id),
        None
    )

    if not target:
        raise HTTPException(
            status_code=404,
            detail="Document not found."
        )

    app_id = target.get("applicationId")

    if not app_id:
        raise HTTPException(
            status_code=404,
            detail="Document application reference is missing."
        )

    require_application_access(app_id, current_user, allow_assigned_reviewer=True, allow_admin=True)

    if normalize_role(current_user) == "reviewer":
        _record_audit_log(
            actor=current_user,
            action="document_opened_by_reviewer",
            target_type="document",
            target_id=doc_id,
            outcome="success",
            details={"applicationId": app_id, "inline": bool(inline)},
        )

    stored_path = target.get("filePath")

    if not stored_path:
        raise HTTPException(
            status_code=404,
            detail="Document file is unavailable."
        )

    storage_root = os.path.realpath(APPLICANT_UPLOADS_DIR)
    resolved_path = os.path.realpath(stored_path)

    try:
        if os.path.commonpath([storage_root, resolved_path]) != storage_root:
            raise HTTPException(
                status_code=403,
                detail="Invalid document storage path."
            )
    except ValueError:
        raise HTTPException(
            status_code=403,
            detail="Invalid document storage path."
        )

    if not os.path.isfile(resolved_path):
        raise HTTPException(
            status_code=404,
            detail="Document file not found on storage."
        )

    filename = os.path.basename(
        target.get("fileName") or resolved_path
    )

    media_type = (
        mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )

    _record_audit_log(
        actor=current_user,
        action="document_downloaded",
        target_type="document",
        target_id=doc_id,
        outcome="success",
        details={"applicationId": target.get("applicationId"), "fileName": filename},
    )

    return FileResponse(
        path=resolved_path,
        media_type=media_type,
        filename=filename,
        headers={"Cache-Control": "private, no-store"}
    )
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB for documents and images
MAX_VIDEO_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB for product videos
APPLICANT_UPLOADS_DIR = os.path.abspath(
    os.getenv(
        "ISENSE_UPLOADS_DIR",
        os.path.join(STORAGE_DIR, "applicant_uploads")
    )
)
os.makedirs(APPLICANT_UPLOADS_DIR, exist_ok=True)

from threading import Lock as ThreadLock

_upload_lock = ThreadLock()

_EXPECTED_MIMES = {
    ".pdf": {"application/pdf", "application/x-pdf", "application/octet-stream"},
    ".png": {"image/png", "application/octet-stream"},
    ".jpg": {"image/jpeg", "image/pjpeg", "application/octet-stream"},
    ".jpeg": {"image/jpeg", "image/pjpeg", "application/octet-stream"},
    ".webp": {"image/webp", "application/octet-stream"},
    ".doc": {"application/msword", "application/octet-stream"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/octet-stream"},
    ".xls": {"application/vnd.ms-excel", "application/octet-stream"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/octet-stream"},
    ".mp4": {"video/mp4", "application/octet-stream"},
    ".mov": {"video/quicktime", "application/octet-stream"},
    ".webm": {"video/webm", "application/octet-stream"},
}


def _validate_upload_content(ext: str, content_type: Optional[str], content_bytes: bytes) -> Optional[str]:
    """Validate non-empty payload, MIME type, and file magic bytes/signature."""
    if not content_bytes:
        return "Uploaded file is empty (0 bytes). Please upload a valid non-empty file."

    ct = (content_type or "").split(";")[0].strip().lower()
    allowed_mimes = _EXPECTED_MIMES.get(ext, set())
    if ct and allowed_mimes and ct not in allowed_mimes:
        return f"Invalid MIME type '{ct}' for '{ext}' file."

    head = content_bytes[:32]
    if ext == ".pdf":
        stripped = content_bytes.lstrip()
        if not stripped.startswith(b"%PDF-"):
            return "Invalid PDF file: missing %PDF- header signature."
        if b"%%EOF" not in content_bytes[-1024:] and b"obj" not in content_bytes[:4096]:
            return "Malformed PDF file: missing valid PDF object/EOF structure."
    elif ext == ".png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "Invalid PNG signature."
    elif ext in {".jpg", ".jpeg"} and not head.startswith(b"\xff\xd8\xff"):
        return "Invalid JPEG signature."
    elif ext == ".webp" and not (head.startswith(b"RIFF") and b"WEBP" in head):
        return "Invalid WEBP signature."
    elif ext in {".docx", ".xlsx"} and not head.startswith(b"PK\x03\x04"):
        return f"Invalid {ext.upper()} archive signature."
    elif ext in {".doc", ".xls"} and not head.startswith(b"\xd0\xcf\x11\xe0"):
        return f"Invalid {ext.upper()} compound document signature."
    elif ext in {".mp4", ".mov"} and b"ftyp" not in head[4:16]:
        return f"Invalid {ext.upper()} video signature."
    elif ext == ".webm" and not head.startswith(b"\x1a\x45\xdf\xa3"):
        return "Invalid WEBM video signature."

    return None


def _format_accurate_file_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{round(num_bytes / 1024, 1)} KB"
    return f"{round(num_bytes / (1024 * 1024), 2)} MB"


def _check_document_suitability_warning(filename: str, category: str) -> Optional[str]:
    """Return a non-blocking advisory warning if filename suggests a clear category mismatch."""
    name = (filename or "").lower()
    cat = (category or "").strip().lower()
    reg_cats = {
        "product specification",
        "test report",
        "manufacturer certificate",
        "quality manual",
        "legal mandate",
    }
    if cat in reg_cats and re.search(r"(?:^|[^a-z0-9])(resume|cv|curriculum[_ -]?vitae|biodata|marksheet|transcript)(?:[^a-z0-9]|$)", name):
        return (
            f"Filename '{filename}' appears to be a personal resume/academic document rather than a {category}. "
            "Flagged for manual reviewer inspection. (Note: filename checks do not verify authenticity.)"
        )
    return None


@app.post("/api/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    applicationId: str = Form("APP-001"),
    category: str = Form("Product Specification"),
    requirementId: Optional[str] = Form(None),
    replaceDocumentId: Optional[str] = Form(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    target_app = require_application_access(applicationId, current_user)
    applicationId = target_app["id"]

    uid_rl = current_user.get("id") if current_user else "anon"
    if not _upload_rate_limiter.allow(f"upload:{uid_rl}", 20, 60):
        raise HTTPException(
            status_code=429,
            detail="Too many document uploads. Please wait a minute before uploading again.",
            headers={"Retry-After": "60"},
        )

    clean_category = (category or "").strip()
    if not clean_category:
        raise HTTPException(status_code=400, detail="Document category is required.")
    category = clean_category

    if requirementId:
        app_reqs = requirements_db.get(applicationId, [])
        if not any(r.get("id") == requirementId for r in app_reqs):
            raise HTTPException(status_code=404, detail="Requirement could not be found for this application.")

    # Extension validation
    ext = os.path.splitext(file.filename)[1].lower() if file.filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Accepted formats include PDF, DOC/DOCX, XLS/XLSX, JPG, PNG, WEBP, MP4, MOV, and WEBM."
        )

    # Read and validate size in chunks, signature, and MIME
    is_video = ext in {".mp4", ".mov", ".webm"}
    size_limit = MAX_VIDEO_SIZE_BYTES if is_video else MAX_FILE_SIZE_BYTES
    limit_mb = 50 if is_video else 15
    chunks: List[bytes] = []
    total_read = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total_read += len(chunk)
        if total_read > size_limit:
            raise HTTPException(
                status_code=400,
                detail=f"File exceeds the {limit_mb} MB limit for this file type. Please upload a smaller file."
            )
        chunks.append(chunk)
    content_bytes = b"".join(chunks)

    validation_error = _validate_upload_content(ext, file.content_type, content_bytes)
    if validation_error:
        raise HTTPException(status_code=400, detail=validation_error)

    file_sha256 = hashlib.sha256(content_bytes).hexdigest()
    formatted_size = _format_accurate_file_size(len(content_bytes))
    doc_id = f"doc-{uuid.uuid4().hex[:6]}"
    original_filename = file.filename or "upload.dat"
    base_name = os.path.basename(original_filename.replace("\\", "/"))
    sanitized_filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", base_name)
    sanitized_filename = re.sub(r"\.{2,}", ".", sanitized_filename)
    safe_name = f"{doc_id}_{sanitized_filename}"
    app_folder = os.path.join(APPLICANT_UPLOADS_DIR, applicationId.upper())
    saved_path = os.path.join(app_folder, safe_name)

    cat_norm = (category or "").strip().lower()
    actor_name = current_user.get("fullName", "Applicant") if current_user else "Applicant"

    with _upload_lock:
        # Application + context scoped deduplication (never deduplicates across unrelated categories/apps)
        for existing in documents_db:
            if existing.get("applicationId", "").lower() != applicationId.lower():
                continue
            if existing.get("status") == "Replaced":
                continue
            if not _document_file_exists_on_disk(existing):
                continue
            same_context = (
                (requirementId and existing.get("requirementId") == requirementId)
                or ((existing.get("category") or "").strip().lower() == cat_norm)
            )
            if same_context and existing.get("sha256") == file_sha256:
                raise HTTPException(
                    status_code=409,
                    detail="Duplicate document: this exact file has already been uploaded for this requirement."
                )

        os.makedirs(app_folder, exist_ok=True)
        try:
            with open(saved_path, "wb") as f_out:
                f_out.write(content_bytes)
        except OSError:
            logger.exception("Failed to persist applicant document.")
            raise HTTPException(
                status_code=500,
                detail="Document could not be saved. Please try again."
            )

        # Explicit replacement workflow: mark prior active doc in same requirement/replace target as Replaced
        replaced_doc = None
        for existing in documents_db:
            if existing.get("applicationId", "").lower() != applicationId.lower():
                continue
            if existing.get("status") == "Replaced":
                continue
            if (replaceDocumentId and existing.get("id") == replaceDocumentId) or (
                requirementId and existing.get("requirementId") == requirementId
            ):
                existing["status"] = "Replaced"
                existing["replacedBy"] = doc_id
                existing["replacedAt"] = datetime.now(timezone.utc).isoformat()
                replaced_doc = existing
                break

        suitability_warning = _check_document_suitability_warning(original_filename, category)
        new_doc = {
            "id": doc_id,
            "applicationId": applicationId,
            "userId": current_user.get("id") if current_user else None,
            "requirementId": requirementId,
            "name": os.path.splitext(original_filename)[0].replace("_", " "),
            "category": category,
            "status": "Uploaded",
            "uploadedAt": datetime.now(timezone.utc).isoformat(),
            "fileName": original_filename,
            "fileSize": formatted_size,
            "fileSizeBytes": len(content_bytes),
            "sha256": file_sha256,
            "fileType": file.content_type or "application/pdf",
            "verificationNote": "Uploaded and awaiting verification.",
            "classificationWarning": suitability_warning,
            "isRequired": True,
            "privacyClassification": "applicant_private",
            "filePath": saved_path
        }

        target_req = None
        if requirementId:
            target_req = next(
                (r for r in requirements_db.get(applicationId, []) if r.get("id") == requirementId),
                None,
            )
        app_docs_snapshot = [
            d for d in documents_db
            if d.get("applicationId", "").lower() == applicationId.lower() and d.get("status") != "Replaced"
        ]

    src_registry = getattr(rag_engine, "source_registry", None) if rag_engine else None
    intel = await asyncio.to_thread(
        run_document_intelligence_pipeline,
        doc=new_doc,
        app=target_app,
        requirement=target_req,
        app_docs=app_docs_snapshot,
        source_registry=src_registry,
    )
    new_doc["intelligence"] = intel
    new_doc["validationStatus"] = intel["decision"]["validationStatus"]
    new_doc["detectedType"] = intel["classification"]["predictedType"]
    combined_warnings = []
    if suitability_warning:
        combined_warnings.append(suitability_warning)
    if intel["classification"].get("isUnsuitable") or intel["classification"].get("categoryMatchesSelection") is False:
        for cw in intel["classification"].get("warnings") or []:
            if cw not in combined_warnings:
                combined_warnings.append(cw)
    if combined_warnings:
        new_doc["classificationWarning"] = " ".join(combined_warnings)
    if intel["decision"]["validationStatus"] in {"REJECTED_AS_UNSUITABLE", "EXTRACTION_FAILED", "ACTION_REQUIRED"}:
        failed = intel["decision"].get("failedChecks") or []
        new_doc["verificationNote"] = failed[0] if failed else intel["decision"].get("recommendedAction")

    with state_lock:
        documents_db.insert(0, new_doc)
        act_title = f"Document Replaced: {category}" if replaced_doc else f"Document Uploaded: {category}"
        act = {
            "id": f"act-{uuid.uuid4().hex[:6]}",
            "applicationId": applicationId,
            "title": act_title,
            "description": f"{original_filename} ({formatted_size}) submitted.",
            "timestamp": "Just now",
            "type": "document_upload",
            "actor": actor_name
        }
        activities_db.insert(0, act)
        try:
            recalculate_app(applicationId)
            save_state_strict()
        except Exception:
            documents_db[:] = [d for d in documents_db if d.get("id") != doc_id]
            activities_db[:] = [x for x in activities_db if x.get("id") != act["id"]]
            recalculate_app(applicationId)
            if os.path.exists(saved_path):
                try:
                    os.remove(saved_path)
                except OSError:
                    pass
            logger.exception("Failed to persist document metadata.")
            raise HTTPException(
                status_code=500,
                detail="Document metadata could not be saved. Please try again."
            )

    up_audit = _record_audit_log(
        actor=current_user,
        action="document_uploaded",
        target_type="document",
        target_id=doc_id,
        outcome="success",
        details={"applicationId": applicationId, "documentId": doc_id, "category": category, "fileName": original_filename, "sizeBytes": len(content_bytes)},
    )
    upload_corr_id = up_audit.get("correlationId")
    actor_uid = current_user.get("id") if current_user else "anonymous"
    actor_rl = (current_user.get("role") or current_user.get("userType") or "manufacturer") if current_user else "anonymous"
    central_audit_service.record_event(
        event_type="document_classified",
        event_category="BUSINESS",
        actor_id=str(actor_uid),
        actor_role=str(actor_rl),
        target_type="document",
        target_id=doc_id,
        application_id=applicationId,
        document_id=doc_id,
        action="classify",
        outcome="SUCCESS",
        severity="INFO",
        correlation_id=upload_corr_id,
        change_summary=f"Classified as {new_doc.get('detectedType')}",
        metadata={"predictedType": new_doc.get("detectedType"), "confidence": intel["classification"].get("confidence")},
    )
    val_status = new_doc.get("validationStatus")
    central_audit_service.record_event(
        event_type="document_rejected_as_unsuitable" if val_status == "REJECTED_AS_UNSUITABLE" else "document_validation_completed",
        event_category="BUSINESS",
        actor_id=str(actor_uid),
        actor_role=str(actor_rl),
        target_type="document",
        target_id=doc_id,
        application_id=applicationId,
        document_id=doc_id,
        action="validate",
        outcome="BLOCKED" if val_status in {"REJECTED_AS_UNSUITABLE", "EXTRACTION_FAILED"} else "SUCCESS",
        severity="MEDIUM" if val_status in {"REJECTED_AS_UNSUITABLE", "EXTRACTION_FAILED", "ACTION_REQUIRED"} else "INFO",
        correlation_id=upload_corr_id,
        change_summary=f"Validation decision: {val_status}",
        metadata={"validationStatus": val_status, "canSatisfyRequirement": intel["decision"].get("canSatisfyRequirement")},
    )

    active_asg = next(
        (a for a in reviewer_assignments_db if a.get("applicationId") == applicationId and a.get("status") == "active"),
        None,
    )
    if active_asg and (
        replaced_doc
        or any(
            d.get("applicationId") == applicationId
            and d.get("requirementId") == requirementId
            and d.get("status") in {"Rejected", "Resubmission Required"}
            for d in documents_db
        )
    ):
        rev_uid = active_asg.get("reviewerId")
        rev_notif = _emit_user_notification(
            recipient_user_id=rev_uid,
            event_type="document_resubmitted",
            title="Corrected document submitted for review",
            message=f"Manufacturer submitted '{original_filename}' for application {applicationId}.",
            link_url=f"/reviewer/applications/{applicationId}",
            idempotency_key=f"doc-resub-{doc_id}",
            application_id=applicationId,
            document_id=doc_id,
        )
        if rev_notif:
            await broadcaster.broadcast("notification_created", {"userId": rev_uid, "notification": rev_notif})

    await broadcaster.broadcast("document_uploaded", {
        "document": new_doc,
        "applicationId": applicationId,
        "activity": act
    })

    return new_doc





@app.delete("/api/documents/{doc_id}")
async def delete_document(
    doc_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    global documents_db

    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    target = next(
        (document for document in documents_db if document.get("id") == doc_id),
        None
    )

    if not target:
        raise HTTPException(
            status_code=404,
            detail="Document not found."
        )

    app_id = target.get("applicationId")

    if not app_id:
        raise HTTPException(
            status_code=404,
            detail="Document application reference is missing."
        )

    target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]

    with state_lock:
        prev_docs = list(documents_db)
        prev_app = dict(target_app)
        documents_db = [
            document for document in documents_db
            if document.get("id") != doc_id
        ]
        try:
            recalculate_app(actual_app_id)
            save_state_strict()
        except Exception:
            documents_db = prev_docs
            target_app.clear()
            target_app.update(prev_app)
            logger.exception("Failed to persist document deletion.")
            raise HTTPException(
                status_code=500,
                detail="Document deletion could not be saved. Please try again."
            )

    _record_audit_log(
        actor=current_user,
        action="document_deleted",
        target_type="document",
        target_id=doc_id,
        outcome="success",
        details={"applicationId": actual_app_id},
    )

    await broadcaster.broadcast(
        "document_deleted",
        {
            "docId": doc_id,
            "applicationId": actual_app_id
        }
    )

    return {
        "success": True,
        "docId": doc_id
    }




      


ALLOWED_DOC_STATUS_MAP = {
    "NOT UPLOADED": "Not Uploaded",
    "UPLOADED": "Uploaded",
    "UNDER REVIEW": "Under Review",
    "UNDER VALIDATION": "Under Review",
    "VERIFIED": "Verified",
    "REJECTED": "Rejected",
    "RESUBMISSION REQUIRED": "Resubmission Required",
}

REVIEWER_ONLY_DOC_STATUSES = {"Verified", "Rejected", "Resubmission Required"}

VALID_DOC_TRANSITIONS = {
    "Not Uploaded": {"Uploaded"},
    "Uploaded": {"Uploaded", "Under Review", "Verified", "Rejected", "Resubmission Required"},
    "Under Review": {"Under Review", "Verified", "Rejected", "Resubmission Required"},
    "Under Validation": {"Under Review", "Verified", "Rejected", "Resubmission Required"},
    "Rejected": {"Uploaded", "Under Review", "Verified", "Rejected", "Resubmission Required"},
    "Resubmission Required": {"Uploaded", "Under Review", "Verified", "Rejected", "Resubmission Required"},
    "Verified": {"Verified", "Under Review", "Rejected", "Resubmission Required"},
}


def _is_authorised_reviewer(user: Dict[str, Any]) -> bool:
    role = (user.get("role") or "").strip().lower()
    user_type = (user.get("userType") or "").strip().lower()
    return role in {"admin", "reviewer"} or user_type in {"admin", "reviewer"}


@app.patch("/api/documents/{doc_id}")
async def update_document(
    doc_id: str,
    payload: UpdateDocStatusRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    target = next(
        (document for document in documents_db if document.get("id") == doc_id),
        None
    )

    if not target:
        raise HTTPException(
            status_code=404,
            detail="Document not found."
        )

    app_id = target.get("applicationId")

    if not app_id:
        raise HTTPException(
            status_code=404,
            detail="Document application reference is missing."
        )

    is_reviewer = _is_authorised_reviewer(current_user)
    if is_reviewer:
        target_app = next((a for a in applications_db if a.get("id", "").lower() == app_id.lower()), None)
        if not target_app:
            raise HTTPException(status_code=404, detail="Application not found.")
        has_any_active_asg = any(
            a.get("applicationId", "").lower() == target_app["id"].lower() and a.get("status") == "active"
            for a in reviewer_assignments_db
        )
        if normalize_role(current_user) == "reviewer" and has_any_active_asg and not _is_reviewer_assigned_to_app(current_user.get("id"), target_app["id"]):
            raise HTTPException(status_code=403, detail="Access denied. This application is not assigned to you.")
    else:
        target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]

    raw_status = (payload.status or "").strip().upper()
    canonical_status = ALLOWED_DOC_STATUS_MAP.get(raw_status)
    if not canonical_status:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid document status '{payload.status}'."
        )

    if canonical_status in REVIEWER_ONLY_DOC_STATUSES and not is_reviewer:
        raise HTTPException(
            status_code=403,
            detail="Only an authorised BIS reviewer or administrator can verify or reject documents."
        )

    if canonical_status in REVIEWER_ONLY_DOC_STATUSES and target_app.get("userId") == current_user.get("id"):
        raise HTTPException(
            status_code=403,
            detail="Applicants and account owners cannot verify or reject their own application documents. An independent reviewer must perform verification."
        )

    if canonical_status in {"Rejected", "Resubmission Required"} and len((payload.note or "").strip()) < 5:
        raise HTTPException(
            status_code=422,
            detail="Reviewer remarks of at least 5 characters are required when rejecting or requesting corrections."
        )

    if canonical_status == "Verified" and target.get("classificationWarning") and len((payload.note or "").strip()) < 10:
        raise HTTPException(
            status_code=400,
            detail="This document is flagged for suitability mismatch. Provide a reviewer justification note (at least 10 characters) before verifying."
        )

    current_status = target.get("status", "Uploaded")
    allowed_next = VALID_DOC_TRANSITIONS.get(current_status, {"Uploaded", "Under Review"})
    if canonical_status not in allowed_next:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid document status transition from '{current_status}' to '{canonical_status}'."
        )

    with state_lock:
        prev_target = dict(target)
        prev_app = dict(target_app)
        target["status"] = canonical_status
        if payload.note:
            target["verificationNote"] = payload.note
        if is_reviewer and canonical_status in REVIEWER_ONLY_DOC_STATUSES:
            now_iso = datetime.now(timezone.utc).isoformat()
            target["verifiedBy"] = current_user.get("id")
            target["verifiedAt"] = now_iso
            history = list(target.get("reviewHistory") or [])
            history.append({
                "id": f"rev-{uuid.uuid4().hex[:8]}",
                "decision": (
                    "accept" if canonical_status == "Verified"
                    else "reject" if canonical_status == "Rejected"
                    else "request_correction"
                ),
                "previousStatus": current_status,
                "newStatus": canonical_status,
                "reviewerId": current_user.get("id"),
                "reviewerName": current_user.get("fullName") or current_user.get("email"),
                "remarks": (payload.note or "").strip(),
                "timestamp": now_iso,
            })
            target["reviewHistory"] = history

        try:
            recalculate_app(actual_app_id)
            save_state_strict()
        except Exception:
            target.clear()
            target.update(prev_target)
            target_app.clear()
            target_app.update(prev_app)
            logger.exception("Failed to persist document update.")
            raise HTTPException(
                status_code=500,
                detail="Document update could not be saved. Please try again."
            )

    doc_action = (
        "document_verified" if canonical_status == "Verified"
        else "document_rejected" if canonical_status == "Rejected"
        else "document_resubmission_requested" if canonical_status == "Resubmission Required"
        else "document_reviewed"
    )
    _record_audit_log(
        actor=current_user,
        action=doc_action,
        target_type="document",
        target_id=doc_id,
        outcome="success",
        details={"applicationId": actual_app_id, "previousStatus": current_status, "newStatus": canonical_status},
    )

    if canonical_status in REVIEWER_ONLY_DOC_STATUSES:
        owner_uid = target_app.get("userId")
        doc_label = target.get("fileName") or target.get("category") or doc_id
        ev_map = {
            "Verified": ("document_accepted", "Document accepted", f"Document '{doc_label}' for application {actual_app_id} has been accepted."),
            "Rejected": ("document_rejected", "Document rejected", f"Document '{doc_label}' for application {actual_app_id} was rejected: {(payload.note or '').strip()}"),
            "Resubmission Required": ("document_correction_requested", "Document correction required", f"Correction requested for '{doc_label}' on application {actual_app_id}: {(payload.note or '').strip()}"),
        }
        ev_type, ev_title, ev_msg = ev_map[canonical_status]
        n_obj = _emit_user_notification(
            recipient_user_id=owner_uid,
            event_type=ev_type,
            title=ev_title,
            message=ev_msg,
            link_url=f"/applications/{actual_app_id}",
            idempotency_key=f"doc-status-{doc_id}-{target.get('verifiedAt', '')}",
            application_id=actual_app_id,
            document_id=doc_id,
        )
        if n_obj:
            await broadcaster.broadcast("notification_created", {"userId": owner_uid, "notification": n_obj})

    await broadcaster.broadcast(
        "document_updated",
        {"document": target}
    )

    return target


class DocumentMetadataCorrectionRequest(BaseModel):
    corrections: Dict[str, str]
    note: Optional[str] = None
    expectedVersion: Optional[int] = None


class AnalyzeDocumentRequest(BaseModel):
    expectedVersion: Optional[int] = None


@app.post("/api/documents/{doc_id}/analyze")
async def analyze_document_endpoint(
    doc_id: str,
    payload: Optional[AnalyzeDocumentRequest] = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    target = next((d for d in documents_db if d.get("id") == doc_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Document not found.")
    if target.get("status") == "Replaced":
        raise HTTPException(status_code=409, detail="Replaced documents cannot be re-analyzed.")
    if target.get("storageIntegrity") == "MISSING_ON_DISK":
        raise HTTPException(status_code=404, detail="Document file is unavailable on disk.")

    app_id = target.get("applicationId")
    if not app_id:
        raise HTTPException(status_code=404, detail="Document application reference is missing.")

    is_reviewer = _is_authorised_reviewer(current_user)
    if is_reviewer:
        target_app = next((a for a in applications_db if a.get("id", "").lower() == app_id.lower()), None)
        if not target_app:
            raise HTTPException(status_code=404, detail="Application not found.")
        has_any_active_asg = any(
            a.get("applicationId", "").lower() == target_app["id"].lower() and a.get("status") == "active"
            for a in reviewer_assignments_db
        )
        if normalize_role(current_user) == "reviewer" and has_any_active_asg and not _is_reviewer_assigned_to_app(current_user.get("id"), target_app["id"]):
            raise HTTPException(status_code=403, detail="Access denied. This application is not assigned to you.")
    else:
        target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]

    with state_lock:
        prev_intel = target.get("intelligence") or {}
        current_ver = int(prev_intel.get("validationVersion", 0))
        if payload and payload.expectedVersion is not None and payload.expectedVersion != current_ver:
            raise HTTPException(
                status_code=409,
                detail=f"Document state conflict: expected version {payload.expectedVersion}, current is {current_ver}."
            )

        target_req = None
        if target.get("requirementId"):
            target_req = next(
                (r for r in requirements_db.get(actual_app_id, []) if r.get("id") == target.get("requirementId")),
                None,
            )
        app_docs_snapshot = [
            d for d in documents_db
            if d.get("applicationId", "").lower() == actual_app_id.lower() and d.get("status") != "Replaced"
        ]
        src_registry = getattr(rag_engine, "source_registry", None) if rag_engine else None
        intel = await asyncio.to_thread(
            run_document_intelligence_pipeline,
            doc=target,
            app=target_app,
            requirement=target_req,
            app_docs=app_docs_snapshot,
            source_registry=src_registry,
            previous_intel=prev_intel,
        )

        target["intelligence"] = intel
        target["validationStatus"] = intel["decision"]["validationStatus"]
        target["detectedType"] = intel["classification"]["predictedType"]
        recalculate_app(actual_app_id)
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="document_reanalysed",
        target_type="document",
        target_id=doc_id,
        outcome="success",
        details={
            "applicationId": actual_app_id,
            "documentId": doc_id,
            "validationVersion": intel.get("validationVersion"),
            "validationStatus": intel["decision"]["validationStatus"],
        },
    )

    return target


@app.patch("/api/documents/{doc_id}/metadata")
async def correct_document_metadata(
    doc_id: str,
    payload: DocumentMetadataCorrectionRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    target = next((d for d in documents_db if d.get("id") == doc_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Document not found.")
    if target.get("status") == "Replaced":
        raise HTTPException(status_code=409, detail="Replaced documents cannot be modified.")

    app_id = target.get("applicationId")
    if not app_id:
        raise HTTPException(status_code=404, detail="Document application reference is missing.")

    is_reviewer = _is_authorised_reviewer(current_user)
    if is_reviewer:
        target_app = next((a for a in applications_db if a.get("id", "").lower() == app_id.lower()), None)
        if not target_app:
            raise HTTPException(status_code=404, detail="Application not found.")
        has_any_active_asg = any(
            a.get("applicationId", "").lower() == target_app["id"].lower() and a.get("status") == "active"
            for a in reviewer_assignments_db
        )
        if normalize_role(current_user) == "reviewer" and has_any_active_asg and not _is_reviewer_assigned_to_app(current_user.get("id"), target_app["id"]):
            raise HTTPException(status_code=403, detail="Access denied. This application is not assigned to you.")
    else:
        target_app = require_application_access(app_id, current_user)
    actual_app_id = target_app["id"]

    if not payload.corrections:
        raise HTTPException(status_code=400, detail="At least one metadata field correction is required.")

    with state_lock:
        prev_intel = target.get("intelligence") or {}
        current_ver = int(prev_intel.get("validationVersion", 0))
        if payload.expectedVersion is not None and payload.expectedVersion != current_ver:
            raise HTTPException(
                status_code=409,
                detail=f"Document state conflict: expected version {payload.expectedVersion}, current is {current_ver}."
            )

        orig_fields = prev_intel.get("extractedFields") or {}
        user_corrected = dict(prev_intel.get("userCorrectedFields") or {})
        history = list(prev_intel.get("correctionHistory") or [])

        now_iso = datetime.now(timezone.utc).isoformat()
        actor_id = current_user.get("id")
        for field_key, new_val in payload.corrections.items():
            clean_key = str(field_key).strip()[:60]
            clean_val = str(new_val).strip()[:200]
            prev_val = user_corrected.get(clean_key, (orig_fields.get(clean_key) or {}).get("value"))
            history.append({
                "field": clean_key,
                "originalExtractedValue": (orig_fields.get(clean_key) or {}).get("value"),
                "previousValue": prev_val,
                "correctedValue": clean_val,
                "source": "USER_CORRECTED",
                "correctedBy": actor_id,
                "correctedAt": now_iso,
                "note": (payload.note or "").strip()[:300] or None,
            })
            user_corrected[clean_key] = clean_val

        prev_snapshot = dict(prev_intel)
        prev_snapshot["correctionHistory"] = history
        prev_snapshot["userCorrectedFields"] = user_corrected

        target_req = None
        if target.get("requirementId"):
            target_req = next(
                (r for r in requirements_db.get(actual_app_id, []) if r.get("id") == target.get("requirementId")),
                None,
            )
        app_docs_snapshot = [
            d for d in documents_db
            if d.get("applicationId", "").lower() == actual_app_id.lower() and d.get("status") != "Replaced"
        ]
        src_registry = getattr(rag_engine, "source_registry", None) if rag_engine else None
        intel = run_document_intelligence_pipeline(
            doc=target,
            app=target_app,
            requirement=target_req,
            app_docs=app_docs_snapshot,
            source_registry=src_registry,
            previous_intel=prev_snapshot,
            user_corrected_fields=user_corrected,
        )

        target["intelligence"] = intel
        target["validationStatus"] = intel["decision"]["validationStatus"]
        target["detectedType"] = intel["classification"]["predictedType"]
        recalculate_app(actual_app_id)
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="document_metadata_corrected",
        target_type="document",
        target_id=doc_id,
        outcome="success",
        details={"applicationId": actual_app_id, "fields": list(payload.corrections.keys())},
    )

    return target









































@app.get("/api/bis/search")
def search_bis(query: str = Query("")):
    cache_key = (query or "").strip().lower()
    cached = app_cache.get("bis_search", cache_key)
    if cached is not None:
        return cached

    from rag_engine import BIS_PRODUCT_STANDARDS
    if not query.strip():
        res = [
            {
                "id": f"std-{i+1}",
                "isNumber": s["standard_code"],
                "title": s["standard_title"],
                "description": s["scope_summary"],
                "source": f"Bureau of Indian Standards — {s['division']}",
                "category": s["category"],
                "relevantSections": [f"Section {j+1}: {req}" for j, req in enumerate(s.get("checklist", []))],
                "mandatoryStatus": s["scheme"],
                "lastUpdated": "2025-01-15"
            }
            for i, s in enumerate(BIS_PRODUCT_STANDARDS)
        ]
        app_cache.set("bis_search", cache_key, res, ttl_seconds=300.0)
        return res

    detected = detect_bis_standard(query)
    retrieved = rag_engine.retrieve(query, top_k=5)

    results = [
        {
            "id": f"detected-{abs(hash(detected['standard_code'])) % 10000}",
            "isNumber": detected["standard_code"],
            "title": detected["standard_title"],
            "description": detected["scope_summary"],
            "source": f"Bureau of Indian Standards — {detected['division']}",
            "category": detected["category"],
            "relevantSections": [f"Section: {item}" for item in detected.get("checklist", [])],
            "mandatoryStatus": detected["scheme"],
            "lastUpdated": "2025-01-15"
        }
    ]

    for c in retrieved:
        if c.standard_code != detected["standard_code"]:
            results.append({
                "id": c.chunk_id,
                "isNumber": c.standard_code,
                "title": c.standard_title,
                "description": c.content,
                "source": f"{c.authority} — {c.clause}",
                "category": c.category,
                "relevantSections": [c.clause],
                "mandatoryStatus": "Mandatory under CRS / QCO",
                "lastUpdated": "2025-01-15"
            })

    final_results = results[:6]
    app_cache.set("bis_search", cache_key, final_results, ttl_seconds=300.0)
    return final_results



@app.get("/api/activity")
@app.get("/api/applications/{app_id}/activity")
def get_activity(
    app_id: Optional[str] = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required."
        )

    if app_id:
        target_app = require_application_access(app_id, current_user, allow_assigned_reviewer=True, allow_admin=True)
        actual_app_id = target_app["id"].lower()

        return [
            activity for activity in activities_db
            if activity.get("applicationId", "").lower() == actual_app_id
        ]

    user_id = current_user.get("id")

    user_app_ids = {
        application["id"].lower()
        for application in applications_db
        if application.get("userId") == user_id
    }

    return [
        activity for activity in activities_db
        if activity.get("applicationId", "").lower() in user_app_ids
    ][:20]





       




















# Dynamic product intake UI schema endpoint
@app.post("/api/ai/product-questionnaire")
async def product_questionnaire(
    payload: ProductQuestionnaireRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    """Return a validated, product-aware questionnaire schema for the frontend.

    This gathers user details only; it does not make a regulatory determination.
    The schema is generated dynamically when an LLM is available and falls back
    to safe product-aware intake choices when generation is unavailable.
    """
    product = (payload.product or "").strip()
    if not product:
        raise HTTPException(status_code=422, detail="Enter a product name first.")
    if len(product) > 120:
        raise HTTPException(status_code=422, detail="Product name must be 120 characters or fewer.")
    # Catalogue matches are investigation candidates, not confirmed applicable standards.
    # Retrieve a wider set so the UI can compare possible product scopes before asking
    # the user differentiating questions.
    catalogue_candidates = rag_engine.catalogue.search(product, top_k=20) if getattr(rag_engine, "catalogue", None) else []
    scope_chunks = rag_engine.retrieve(
        f"{product} product scope design intended use exclusions standard revision amendment",
        top_k=12,
    )
    scope_evidence = [
        {
            "standard_code": chunk.standard_code,
            "standard_title": chunk.standard_title,
            "clause": chunk.clause,
            "text": chunk.content,
            "source_url": chunk.source_url,
        }
        for chunk in scope_chunks
    ]
    schema = build_questionnaire(
        product,
        getattr(rag_engine, "llm_provider", None),
        catalogue_candidates=catalogue_candidates,
        scope_evidence=scope_evidence,
    )
    # Expose candidates and supporting scope excerpts independently of the generated
    # questionnaire, allowing the client to render a comparison before asking questions.
    schema["candidateStandards"] = [
        {
            "is_number": item.get("is_number"),
            "title": item.get("title"),
            "technical_department": item.get("technical_department"),
            "sectional_committee": item.get("sectional_committee"),
            "standard_type": item.get("standard_type"),
            "published_on": item.get("published_on"),
            "source_url": item.get("source_url"),
            "evidence_level": "catalogue_metadata_only",
            "applicability": "unconfirmed",
        }
        for item in catalogue_candidates
        if isinstance(item, dict) and item.get("is_number") and item.get("title")
    ]
    schema["scopeEvidence"] = [
        {
            "standard_code": row.get("standard_code"),
            "standard_title": row.get("standard_title"),
            "clause": row.get("clause"),
            "text": str(row.get("text") or "")[:1800],
            "source_url": row.get("source_url"),
        }
        for row in scope_evidence
    ]
    schema["revisionPolicy"] = (
        "Keep each available edition and amendment as a separate source record. "
        "Do not assume the newest-looking catalogue title is current or that a standard is mandatory "
        "without current official evidence."
    )
    schema["conversationId"] = payload.conversationId
    schema["submitEndpoint"] = "/api/ai/chat"
    schema["redirectPath"] = f"/apps?product={quote(product)}"
    return schema


# Core Grounded RAG Chat Endpoint
@app.post("/api/ai/chat")
async def ai_chat(
    payload: AIChatRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    user_id = current_user.get("id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid authenticated user.")

    if not _chat_rate_limiter.allow(f"chat:{user_id}", 30, 60):
        raise HTTPException(
            status_code=429,
            detail="Too many AI chat requests. Please wait a minute before sending more queries.",
            headers={"Retry-After": "60"},
        )

    app_context = None
    if payload.applicationId:
        app_context = require_application_access(payload.applicationId, current_user)

    convo_id = payload.conversationId or f"web-{uuid.uuid4().hex[:10]}"

    try:
        chat_result = conversational_assistant.process_turn(
            conversation_id=convo_id,
            message=payload.message,
            user_id=user_id,
            channel="web",
            application_context=app_context
        )
    except PermissionError:
        logger.warning(
            "Rejected conversation access for authenticated user %s",
            user_id
        )
        raise HTTPException(
            status_code=403,
            detail="Conversation access denied."
        )







    reply = {
        "id": f"msg-{uuid.uuid4().hex[:8]}",
        "role": "assistant",
        "content": chat_result["content"],
        "timestamp": datetime.now().strftime("%I:%M %p"),
        "sources": chat_result.get("sources", []),
        "confidence": chat_result.get("confidence", 0.0),
        "insufficient_evidence": chat_result.get("insufficient_evidence", False),
        "warnings": chat_result.get("warnings", []),
        "conversationId": chat_result.get("conversation_id", convo_id),
        "status": chat_result.get("status", "active"),
        "provider": "ISense Grounded Conversational RAG"
    }

    if app_context:
        act = {
            "id": f"act-{uuid.uuid4().hex[:6]}",
            "applicationId": app_context["id"],
            "title": "AI Assistant Query",
            "description": f"Inquired about: {payload.message[:45]}...",
            "timestamp": "Just now",
            "type": "ai_query",
            "actor": current_user.get("fullName", "Applicant")
        }
        activities_db.insert(0, act)
        save_state()

    # Realtime notifications remain disabled until user-specific delivery is secured.
    return reply


# ==============================================================================
# Meta WhatsApp Cloud API Webhook Integration & Message Parsing
# ==============================================================================

from rag.conversation import is_greeting, is_farewell, is_thanks

def is_greeting_message(text: str) -> bool:
    """Use the shared multilingual greeting detector for WhatsApp."""
    value = (text or "").strip()

    # Standard identifiers must never be consumed as greetings.
    if re.search(r"\b(?:is|iso)\s*[-:]?\s*\d", value, re.IGNORECASE):
        return False

    return is_greeting(value)

def get_whatsapp_greeting_response() -> Dict[str, Any]:
    """Generates informative introductory greeting for WhatsApp users."""
    content = (
        "👋 *Welcome to ISense — Your BIS Regulatory Assistant!*\n\n"
        "I provide verified compliance guidance for **Bureau of Indian Standards (BIS)** certifications, "
        "mandatory Indian Standards, laboratory testing protocols, and portal filings.\n\n"
        "💡 *How to ask me:* \n"
        "• *Product Inquiries*: e.g., _\"What standard applies to LED lamps?\"_ or _\"Rc car\"_\n"
        "• *Standard Requirements*: e.g., _\"Explain testing clauses for IS 16102\"_\n"
        "• *Process Guidance*: e.g., _\"Documents required for ISI Mark certification\"_\n\n"
        "What product or Indian Standard would you like to explore?"
    )
    return {
        "content": content,
        "sources": [],
        "confidence": 1.0,
        "insufficient_evidence": False,
        "is_greeting": True
    }

def should_open_product_intake_flow(text: str) -> bool:
    """Return True for a likely product-only message, not greetings or BIS questions."""
    value = " ".join((text or "").strip().split())
    if not value or len(value) > 180 or "?" in value:
        return False

    lower = value.casefold()
    # Normalize elongated chat spellings only for intent checks (e.g. Hiii -> hi).
    normalized = re.sub(r"(.)\1+", r"\1", lower)
    conversational_short_replies = {
        "hi", "hello", "hey", "yo", "hiya", "good morning", "good afternoon",
        "good evening", "thanks", "thank you", "thx", "ty", "bye", "goodbye",
        "ok", "okay", "k", "yes", "yeah", "yep", "no", "nope", "hmm", "hm",
        "sure", "fine", "great", "cool", "start", "help", "cancel", "stop",
    }
    if normalized in conversational_short_replies:
        return False

    # Standard-number mentions should go directly to the RAG assistant.
    if re.search(r"\b(?:is|iso)\s*[-:]?\s*\d", lower):
        return False

    # Messages that already ask a regulatory question should go directly to RAG.
    question_terms = (
        "what ", "how ", "which ", "why ", "when ", "where ", "is it", "does it",
        "document", "checklist", "standard", "bis ", "qco", "fee", "fees",
        "test", "testing", "certification", "mandatory", "register", "registration",
        "apply", "application", "requirement", "requirements", "license", "licence",
        "marking", "renewal",
    )
    if any(term in lower for term in question_terms):
        return False

    # Product names/descriptions with at most 10 words start the guided intake.
    # General short greetings and acknowledgements have already been excluded.
    return len(value.split()) <= 10

def format_flow_submission(raw_text: str) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict) and isinstance(parsed.get("flow_response"), dict):
            return parsed["flow_response"]
        if isinstance(parsed, dict) and isinstance(parsed.get("response_json"), dict):
            return parsed["response_json"]
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        return None
    return None

def flow_submission_to_query(values: Dict[str, Any]) -> str:
    """Turn submitted Flow fields into a grounded user query; never treat them as evidence."""
    labels = {
        "product_name": "Product", "product_type": "Product type", "material": "Material",
        "capacity": "Capacity/size/rating", "insulation": "Construction/insulation",
        "intended_use": "Intended use", "origin": "Manufacturing origin",
        "help_needed": "Requested BIS guidance", "specifications": "Specifications",
        "age_group": "Intended user/age group", "power_source": "Power source",
    }
    lines = ["The user submitted the ISense WhatsApp product-intake form. These are user-provided product details, not regulatory evidence:"]
    for key, value in values.items():
        if key in {"flow_token", "screen", "action"} or value in (None, "", []):
            continue
        label = labels.get(key, re.sub(r"[_-]+", " ", str(key)).strip().title())
        lines.append(f"- {label}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}")
    lines.append("Identify relevant official BIS evidence for this product and requested guidance. Ask a focused follow-up if evidence or product details are insufficient; do not infer legal applicability from these answers alone.")
    return "\n".join(lines)

def extract_whatsapp_message(msg: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """
    Safely extracts text content and normalized message type from Meta WhatsApp message object.
    Supports standard text, interactive buttons/lists, and quick replies.
    Returns (message_text, message_type).
    """
    msg_type = msg.get("type", "text")
    if msg_type == "text":
        txt_val = msg.get("text")
        if isinstance(txt_val, dict):
            return txt_val.get("body", "").strip(), "text"
        elif isinstance(txt_val, str):
            return txt_val.strip(), "text"
    elif msg_type == "interactive":
        interactive = msg.get("interactive", {})
        if isinstance(interactive, dict):
            nfm = interactive.get("nfm_reply", {})
            if isinstance(nfm, dict) and nfm.get("response_json"):
                response_json = nfm.get("response_json")
                if isinstance(response_json, str):
                    try:
                        response_json = json.loads(response_json)
                    except Exception:
                        response_json = {"raw_response": response_json}
                return json.dumps({"flow_response": response_json, "flow_token": nfm.get("flow_token")}, ensure_ascii=False), "flow_submission"
            btn = interactive.get("button_reply", {})
            if isinstance(btn, dict) and btn.get("title"):
                return btn.get("title", "").strip(), "interactive"
            lst = interactive.get("list_reply", {})
            if isinstance(lst, dict) and lst.get("title"):
                return lst.get("title", "").strip(), "interactive"
    elif msg_type == "button":
        btn = msg.get("button", {})
        if isinstance(btn, dict) and btn.get("text"):
            return btn.get("text", "").strip(), "button"
        elif isinstance(btn, str):
            return btn.strip(), "button"

    # Fallback to check if body exists
    txt_val = msg.get("text")
    if isinstance(txt_val, dict) and txt_val.get("body"):
        return txt_val.get("body", "").strip(), msg_type or "text"

    return None, msg_type

@app.post("/api/whatsapp/flow")
async def whatsapp_flow_data_exchange(
    request: Request,
    x_hub_signature_256: Optional[str] = Header(None, alias="X-Hub-Signature-256"),
):
    """Meta WhatsApp Flows encrypted data-exchange endpoint."""
    raw_body = await request.body()
    config = WhatsAppConfig.from_env()
    # If the Flow is attached to this Meta app, validate the request signature.
    if config.app_secret:
        if not x_hub_signature_256 or not verify_webhook_signature(raw_body, x_hub_signature_256, config.app_secret):
            logger.warning("Rejected WhatsApp Flow request: invalid or missing signature")
            return PlainTextResponse(content="Invalid signature", status_code=432)
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Expected encrypted Flow object")
        encrypted_response = process_encrypted_request(payload)
        return PlainTextResponse(content=encrypted_response, media_type="text/plain")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("WhatsApp Flow data exchange failed: %s", type(exc).__name__)
        # 421 asks Meta to refresh its public key and retry after decryption failures.
        raise HTTPException(status_code=421, detail="Flow request could not be decrypted or processed")

@app.get("/api/webhook/whatsapp")
def verify_whatsapp_webhook(
    mode: Optional[str] = Query(None, alias="hub.mode"),
    token: Optional[str] = Query(None, alias="hub.verify_token"),
    challenge: Optional[str] = Query(None, alias="hub.challenge")
):
    """
    Meta WhatsApp Cloud API Webhook Verification Endpoint.
    Validates hub.mode and hub.verify_token against configured WHATSAPP_VERIFY_TOKEN
    using constant-time comparison, and returns hub.challenge as required by Meta Developer Platform.
    """
    config = WhatsAppConfig.from_env()
    expected_token = config.verify_token
    if not expected_token:
        logger.error("WHATSAPP_VERIFY_TOKEN is not configured on the server.")
        raise HTTPException(status_code=403, detail="Webhook verification token not configured")

    if mode == "subscribe" and token and hmac.compare_digest(token, expected_token):
        logger.info(f"Meta WhatsApp webhook verified successfully. Challenge: {challenge}")
        return PlainTextResponse(content=challenge or "")

    logger.warning("WhatsApp webhook verification failed: token mismatch or invalid mode.")
    raise HTTPException(status_code=403, detail="Verification token mismatch")

@app.post("/api/webhook/whatsapp")
async def handle_whatsapp_webhook(
    request: Request,
    x_hub_signature_256: Optional[str] = Header(None, alias="X-Hub-Signature-256")
):
    """
    Meta WhatsApp Cloud API Incoming Message Handler.
    - Verifies raw request body against X-Hub-Signature-256 with HMAC-SHA256 constant-time comparison.
    - Safely parses JSON payloads and handles malformed requests without crashing.
    - Silently and safely acknowledges Meta status updates (sent, delivered, read) without RAG invocation.
    - Deduplicates incoming messages using persistent durable_message_store against Meta webhook retries.
    - Distinguishes greetings (Hi, Hello) from technical product/standard queries (Rc car, IS 16102).
    - Processes text inquiries via BISRAGEngine.answer_query() preserving regulatory grounding.
    - Formats and dispatches grounded responses to WhatsApp users via authenticated Meta Cloud API.
    - Updates local dashboard activities and broadcasts real-time SSE updates.
    """
    config = WhatsAppConfig.from_env()
    raw_body = await request.body()

    # 1. Enforce HMAC-SHA256 signature verification.
    # Production must fail closed if the secret or signature is missing.
    if is_production() and not config.app_secret:
        logger.error(
            "WhatsApp webhook rejected: WHATSAPP_APP_SECRET is not configured."
        )
        raise HTTPException(
            status_code=503,
            detail="WhatsApp webhook signature verification is not configured."
        )

    if not config.app_secret:
        if x_hub_signature_256:
            logger.warning(
                "WhatsApp webhook rejected: signature supplied but app secret is missing."
            )
            raise HTTPException(
                status_code=503,
                detail="WhatsApp signature verification is not configured."
            )

        logger.warning(
            "Unsigned WhatsApp webhook accepted in non-production environment."
        )
    else:
        if not x_hub_signature_256:
            logger.warning("Rejected WhatsApp webhook: missing signature.")
            raise HTTPException(
                status_code=401,
                detail="Missing X-Hub-Signature-256 header."
            )

        if not verify_webhook_signature(
            raw_body,
            x_hub_signature_256,
            config.app_secret
        ):
            logger.warning("Rejected WhatsApp webhook: invalid signature.")
            raise HTTPException(
                status_code=403,
                detail="Invalid request signature."
            )
    # 2. Parse payload safely
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception as e:
        logger.error(f"Malformed WhatsApp webhook JSON payload: {e}")
        raise HTTPException(status_code=400, detail="Malformed JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload structure: expected JSON object")

    try:
        entries = payload.get("entry", [])
        if not entries:
            return {"status": "ok", "message": "no_entries"}

        for entry in entries:
            for change in entry.get("changes", []):
                val = change.get("value", {})

                # 3. Handle Status Updates (sent, delivered, read, failed) safely without triggering RAG
                statuses = val.get("statuses", [])
                if statuses and not val.get("messages"):
                    if get_database_url():
                        with get_db() as pg_session:
                            for st in statuses:
                                meta_msg_id = st.get("id")
                                meta_status = str(st.get("status") or "").lower()
                                if not meta_msg_id:
                                    continue
                                if meta_status in ("delivered", "read"):
                                    PostgresRepository.update_delivery_status_by_provider_ref_tx(
                                        pg_session,
                                        channel="whatsapp",
                                        provider_ref=meta_msg_id,
                                        status="DELIVERED",
                                        provider_response_category=f"META_{meta_status.upper()}",
                                    )
                                elif meta_status == "sent":
                                    PostgresRepository.update_delivery_status_by_provider_ref_tx(
                                        pg_session,
                                        channel="whatsapp",
                                        provider_ref=meta_msg_id,
                                        status="SENT_TO_PROVIDER",
                                        provider_response_category="META_SENT",
                                    )
                                elif meta_status == "failed":
                                    errs = st.get("errors") or []
                                    err_code = errs[0].get("code") if errs and isinstance(errs[0], dict) else "unknown"
                                    PostgresRepository.update_delivery_status_by_provider_ref_tx(
                                        pg_session,
                                        channel="whatsapp",
                                        provider_ref=meta_msg_id,
                                        status="FAILED",
                                        provider_response_category=f"META_FAILED_{err_code}",
                                        failure_category="PROVIDER_DELIVERY_FAILED",
                                        error_summary=f"Meta webhook reported delivery failure (code {err_code}).",
                                    )
                    logger.info(f"Safely acknowledged Meta status update for {len(statuses)} message(s).")
                    return {"status": "ok", "event": "status_update_acknowledged"}

                messages = val.get("messages", [])
                for msg in messages:
                    msg_id = msg.get("id")
                    # 4. Deduplicate incoming messages using persistent store
                    if msg_id and await durable_message_store.is_processed(msg_id):
                        logger.info(f"Skipping duplicate WhatsApp message id: {msg_id}")
                        return {"status": "ok", "message": "duplicate_message_ignored"}

                    if msg_id:
                        await durable_message_store.mark_processed(msg_id)

                    from_number = msg.get("from", "919876543210")
                    text_body, msg_type = extract_whatsapp_message(msg)

                    # WhatsApp Flow submissions arrive as interactive.nfm_reply.
                    if msg_type == "flow_submission" and text_body:
                        flow_values = format_flow_submission(text_body) or {}
                        text_body = flow_submission_to_query(flow_values)
                        msg_type = "text"
                        logger.info("Received ISense product-intake Flow submission from %s", from_number[-4:])

                    # Product intake is handled as a conversational questionnaire below; it does not require Flow publishing.

                    # Handle unsupported media/events
                    if text_body is None and msg_type != "text":
                        logger.info(f"Received unsupported message type '{msg_type}' from {from_number}")
                        unsupported_reply = (
                            "👋 *ISense BIS Regulatory Assistant*\n\n"
                            "Currently, I assist with text questions regarding Indian Standards (IS), laboratory testing clauses, "
                            "and BIS certification guidelines.\n\n"
                            "Please send your inquiry as a text message."
                        )
                        if config.is_configured():
                            try:
                                await whatsapp_client.send_raw_text(from_number, unsupported_reply)
                            except Exception as ex:
                                logger.error(f"Failed to send unsupported type notice: {type(ex).__name__}")

                        return {
                            "status": "ok",
                            "event": "unsupported_message_type",
                            "type": msg_type
                        }

                    if not text_body:
                        continue

                    # Option 1: conversational product intake through WhatsApp buttons/lists.
                    # Unlike native WhatsApp Flows, this path works without Flow publication.
                    active_questionnaire = whatsapp_product_questionnaire.has_session(from_number)

                    # Do not consume greetings as questionnaire answers. This is
                    # especially important when a prior question is still pending.
                    if (
                        config.is_configured()
                        and active_questionnaire
                        and is_greeting_message(text_body or "")
                    ):
                        await whatsapp_client.send_raw_text(
                            from_number,
                            "You're currently answering a product questionnaire. Please answer the question already shown, or type *cancel* to stop. Your greeting was not recorded as an answer."
                        )
                        return {
                            "status": "success",
                            "event": "questionnaire_waiting_for_answer",
                        }

                    starts_questionnaire = (
                        msg_type == "text"
                        and should_open_product_intake_flow(text_body)
                        and not active_questionnaire
                    )
                    if config.is_configured() and (active_questionnaire or starts_questionnaire):
                        q_result = (
                            whatsapp_product_questionnaire.handle_reply(from_number, text_body)
                            if active_questionnaire
                            else whatsapp_product_questionnaire.start(
                                from_number,
                                text_body,
                                llm_provider=getattr(rag_engine, "llm_provider", None),
                                catalogue=getattr(rag_engine, "catalogue", None),
                                scope_evidence=rag_engine.retrieve(
                                    f"{text_body} product scope design intended use applicable Indian Standard",
                                    top_k=6,
                                ),
                            )
                        )

                        if q_result.get("handled"):
                            if q_result.get("cancelled"):
                                await whatsapp_client.send_raw_text(
                                    from_number,
                                    q_result.get("message", "Product questions cancelled.")
                                )
                                return {"status": "success", "event": "product_questionnaire_cancelled"}

                            if q_result.get("complete"):
                                await whatsapp_client.send_raw_text(from_number, q_result.get("message", "Thanks. Checking BIS sources now."))
                                try:
                                    conversational_assistant.rag_engine = rag_engine
                                    rag_result = conversational_assistant.process_turn(
                                        conversation_id=from_number,
                                        message=q_result["rag_query"],
                                        channel="whatsapp"
                                    )
                                except Exception as conv_err:
                                    logger.error("Conversational questionnaire RAG failed: %s", type(conv_err).__name__)
                                    rag_result = {
                                        "content": (
                                            "I collected your product details, but could not retrieve a reliable answer right now. "
                                            "Please check current official information at https://www.bis.gov.in"
                                        ),
                                        "sources": [],
                                        "confidence": 0.0,
                                        "insufficient_evidence": True,
                                        "warnings": ["RAG processing failed after product questionnaire."],
                                    }

                                await whatsapp_client.send_rag_response(
                                    recipient_wa_id=from_number,
                                    rag_content=rag_result.get("content", ""),
                                    sources=rag_result.get("sources", []),
                                    insufficient_evidence=rag_result.get("insufficient_evidence", False),
                                )
                                return {
                                    "status": "success",
                                    "event": "product_questionnaire_completed",
                                    "category": q_result.get("category"),
                                }

                            # Free-text fields should accept a typed answer; choice fields use lists.
                            if q_result.get("input_type") == "text" or not q_result.get("options"):
                                await whatsapp_client.send_raw_text(
                                    from_number,
                                    q_result.get("message", "Please type your answer.")
                                )
                            else:
                                list_result = await whatsapp_client.send_interactive_list(
                                    recipient_wa_id=from_number,
                                    message_text=q_result.get("message", "Choose an option."),
                                    options=q_result.get("options", []),
                                    button_title=q_result.get("list_title", "Choose answer"),
                                    section_title="Choices",
                                )
                                if not list_result.get("success"):
                                    fallback = q_result.get("message", "Please reply with one of these options.")
                                    fallback += "\n\n" + "\n".join(
                                        f"{idx + 1}. {option}"
                                        for idx, option in enumerate(q_result.get("options", []))
                                    )
                                    await whatsapp_client.send_raw_text(from_number, fallback)

                            return {
                                "status": "success",
                                "event": "product_questionnaire_step",
                                "question": q_result.get("question_number"),
                                "total_questions": q_result.get("total_questions"),
                            }

                    # 5. Routing: Account-Linked vs Unlinked WhatsApp Handling
                    try:
                        norm_e164 = normalize_e164_phone(from_number)
                    except WhatsAppLinkingError:
                        norm_e164 = f"+{re.sub(r'[^0-9]', '', str(from_number))}"

                    active_link = whatsapp_link_store.get_active_link_by_phone(from_number)
                    if active_link and registration_store.is_user_deleted(active_link["user_id"]):
                        whatsapp_link_store.delete_user_data(active_link["user_id"])
                        active_link = None
                    lower_body = (text_body or "").lower()
                    is_private_account_query = any(
                        kw in lower_body
                        for kw in ("my application", "my documents", "my status", "my account", "app-")
                    )

                    if not active_link and is_private_account_query:
                        unlinked_msg = (
                            "Your WhatsApp number is not linked to an ISense account yet. "
                            "To access your BIS applications or documents, sign in to ISense -> Settings -> Account & WhatsApp Sync "
                            "and verify this number with a one-time code."
                        )
                        if config.is_configured():
                            try:
                                await whatsapp_client.send_raw_text(from_number, unlinked_msg)
                            except Exception as send_err:
                                logger.error(f"Failed to dispatch unlinked notice: {type(send_err).__name__}")
                        return {
                            "status": "rejected_unlinked",
                            "accountLinked": False,
                            "recipient": from_number,
                            "response": unlinked_msg,
                            "sources": [],
                        }

                    linked_user_id = active_link["user_id"] if active_link else None
                    linked_app_ctx = None
                    if active_link:
                        whatsapp_link_store.touch_last_message(active_link["id"])
                        user_apps = [
                            a for a in applications_db
                            if isinstance(a, dict) and a.get("userId") == linked_user_id
                        ]
                        if user_apps:
                            latest_app = user_apps[-1]
                            linked_app_ctx = {
                                "applicationId": latest_app.get("id"),
                                "productName": latest_app.get("productName"),
                                "standardCode": latest_app.get("standardCode"),
                                "status": latest_app.get("status"),
                            }
                        wa_conversation_id = f"wa:{linked_user_id}:{active_link['phone_number']}"
                    else:
                        wa_conversation_id = f"wa:unlinked:{norm_e164}"

                    logger.info(
                        "Routing WhatsApp inquiry (linked=%s) to conversational engine...",
                        bool(active_link),
                    )
                    try:
                        conversational_assistant.rag_engine = rag_engine
                        rag_result = conversational_assistant.process_turn(
                            conversation_id=wa_conversation_id,
                            message=text_body,
                            user_id=linked_user_id,
                            channel="whatsapp",
                            application_context=linked_app_ctx,
                        )
                    except Exception as conv_err:
                        logger.error(f"Error in conversational engine processing for WhatsApp: {type(conv_err).__name__}")
                        rag_result = {
                            "content": (
                                "We encountered a temporary error retrieving regulatory records for your inquiry. "
                                "Please verify standard requirements directly at the official BIS portal: https://www.bis.gov.in"
                            ),
                            "sources": [],
                            "confidence": 0.0,
                            "insufficient_evidence": True,
                            "warnings": ["Conversational processing exception encountered."]
                        }

                    # 6 & 7. Format & Dispatch answer to WhatsApp sender via Meta Cloud API
                    if config.is_configured():
                        try:
                            await whatsapp_client.send_rag_response(
                                recipient_wa_id=from_number,
                                rag_content=rag_result.get("content", ""),
                                sources=rag_result.get("sources", []),
                                insufficient_evidence=rag_result.get("insufficient_evidence", False)
                            )
                        except Exception as send_err:
                            logger.error(f"Failed to dispatch WhatsApp reply via Meta API: {type(send_err).__name__}")

                    # Record activity only for verified linked accounts (never leak/hardcode APP-001)
                    if active_link and linked_app_ctx and linked_app_ctx.get("applicationId"):
                        act = {
                            "id": f"act-{uuid.uuid4().hex[:6]}",
                            "applicationId": linked_app_ctx["applicationId"],
                            "userId": linked_user_id,
                            "title": f"WhatsApp Inquiry ({active_link['phone_number']})",
                            "description": f"Query: {text_body[:45]}...",
                            "timestamp": "Just now",
                            "type": "whatsapp_sync",
                            "actor": f"WhatsApp User ({active_link['phone_number'][-4:]})"
                        }
                        activities_db.insert(0, act)
                        save_state()

                        await broadcaster.broadcast("whatsapp_inquiry", {
                            "userId": linked_user_id,
                            "query": text_body,
                            "answer": rag_result.get("content"),
                            "sources": rag_result.get("sources"),
                            "activity": act
                        })

                    return {
                        "status": "success",
                        "accountLinked": bool(active_link),
                        "recipient": from_number,
                        "response": rag_result.get("content"),
                        "sources": rag_result.get("sources", []),
                        "disclaimer": "ISense provides guidance assistance; final certification decisions rest solely with the Bureau of Indian Standards (BIS)."
                    }

        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error handling WhatsApp webhook: {type(e).__name__}")
        raise HTTPException(status_code=500, detail="Internal webhook processing error")

@app.get("/api/whatsapp/status")
def get_whatsapp_status():
    """
    Returns WhatsApp Cloud API integration status and configuration readiness.
    Strictly conceals all tokens, verification secrets, and app secrets.
    """
    config = WhatsAppConfig.from_env()
    readiness = config.get_readiness_report()
    status_label = "ready" if readiness["configured"] else "unconfigured"

    return {
        "status": status_label,
        "service": f"Meta WhatsApp Cloud API (Graph {config.graph_api_version})",
        "webhookEndpoint": "/api/webhook/whatsapp",
        "readiness": readiness,
        "supportedChannels": ["WhatsApp Cloud API", "Web Portal SaaS"],
        "disclaimer": "ISense is an assistance platform; official certification decisions remain strictly with BIS."
    }


class WhatsAppLinkRequestOTP(BaseModel):
    phoneNumber: str


class WhatsAppLinkVerifyOTP(BaseModel):
    phoneNumber: str
    otp: str


@app.get("/api/whatsapp/link")
def get_whatsapp_link_status(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return whatsapp_link_store.get_user_status(current_user["id"])


@app.post("/api/whatsapp/link/request-otp")
async def request_whatsapp_link_otp(
    payload: WhatsAppLinkRequestOTP,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    config = WhatsAppConfig.from_env()
    if not config.is_configured():
        raise HTTPException(
            status_code=503,
            detail="WhatsApp Business messaging provider is not configured. Configure WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID to send verification codes."
        )

    whatsapp_link_store.release_if_owner_inactive(payload.phoneNumber, _is_whatsapp_owner_active)
    try:
        challenge = whatsapp_link_store.create_otp_challenge(current_user["id"], payload.phoneNumber)
    except WhatsAppLinkingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    wa_recipient = challenge["e164Phone"].lstrip("+")
    otp_message = (
        f"ISense Verification Code: {challenge['otp']}\n\n"
        "Enter this 6-digit code in ISense Settings to link your WhatsApp number. "
        "This code expires in 10 minutes. Do not share it with anyone."
    )
    try:
        send_res = await whatsapp_client.send_raw_text(wa_recipient, otp_message)
        if isinstance(send_res, dict) and send_res.get("error"):
            whatsapp_link_store.rollback_pending_challenge(current_user["id"], challenge["challengeId"])
            raise HTTPException(
                status_code=502,
                detail="Failed to deliver OTP via WhatsApp Business provider. Please verify your number and provider configuration."
            )
    except HTTPException:
        raise
    except Exception:
        whatsapp_link_store.rollback_pending_challenge(current_user["id"], challenge["challengeId"])
        raise HTTPException(
            status_code=502,
            detail="Unable to reach WhatsApp Business provider to send verification code."
        )

    return {
        "status": "pending_verification",
        "maskedPhone": challenge["maskedPhone"],
        "expiresInSeconds": challenge["expiresInSeconds"],
        "message": f"Verification code sent via WhatsApp to {challenge['maskedPhone']}."
    }


@app.post("/api/whatsapp/link/verify")
def verify_whatsapp_link_otp(
    payload: WhatsAppLinkVerifyOTP,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    try:
        return whatsapp_link_store.verify_otp(current_user["id"], payload.phoneNumber, payload.otp)
    except WhatsAppLinkingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@app.delete("/api/whatsapp/link")
def disconnect_whatsapp_link(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user)
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return whatsapp_link_store.unlink_user(current_user["id"])


def _is_admin(user: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(user, dict):
        return False
    return normalize_role(user) in {"admin", "security_admin", "super_admin"}


def _require_admin(current_user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not _is_admin(current_user):
        _record_audit_log(
            actor=current_user,
            action="admin_access_denied",
            target_type="admin_api",
            target_id="admin",
            outcome="denied",
        )
        save_state()
        raise HTTPException(
            status_code=403,
            detail="Administrator privileges required.",
        )
    return current_user


def bootstrap_admin_from_env() -> None:
    """Controlled bootstrap: only promotes an explicitly configured existing verified user."""
    target_email = (os.getenv("ISENSE_BOOTSTRAP_ADMIN_EMAIL") or "").strip().lower()
    if not target_email:
        return
    target_user = next(
        (u for u in users_db.values() if isinstance(u, dict) and u.get("email", "").strip().lower() == target_email),
        None,
    )
    if not target_user or _is_admin(target_user):
        return
    if target_user.get("accountStatus") in {"pending_verification", "deleting", "suspended"}:
        return
    target_user["role"] = "admin"
    target_user["userType"] = "Admin"
    target_user["roleChangedAt"] = datetime.now(timezone.utc).isoformat()
    target_user["roleChangedBy"] = "env_bootstrap"
    _record_audit_log(
        actor={"id": "system", "email": "system", "role": "system"},
        action="admin_bootstrap",
        target_type="user",
        target_id=target_user.get("id", target_email),
        outcome="success",
        details={"email": target_email},
    )
    save_state()


bootstrap_admin_from_env()


@app.middleware("http")
async def _track_api_error_stats(request: Request, call_next):
    path = request.url.path or ""
    if path.startswith("/api/"):
        client_ip = _get_client_ip(request)
        if not (not is_production_environment and client_ip == "testclient"):
            if not _api_rate_limiter.allow(f"api:{client_ip}", 240, 60):
                _api_error_stats["total4xx"] += 1
                return JSONResponse(
                    status_code=429,
                    content={"detail": "API rate limit exceeded. Please slow down."},
                    headers={"Retry-After": "60"},
                )

    response = await call_next(request)
    if response.status_code >= 500:
        _api_error_stats["total5xx"] += 1
    elif response.status_code >= 400:
        _api_error_stats["total4xx"] += 1

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if path.startswith("/api/auth/") or path.startswith("/api/admin/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


class AdminSuspendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Optional[str] = Field(default="Suspended by administrator", max_length=300)


class AdminRoleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str


class AdminReactivateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Optional[str] = Field(default="Reactivated by administrator", max_length=300)


@app.get("/api/admin/overview")
def get_admin_overview(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_admin(current_user)

    app_by_id = {
        str(a.get("id", "")).lower(): a
        for a in applications_db
        if isinstance(a, dict) and a.get("id")
    }
    user_by_id = {
        u.get("id"): u
        for u in users_db.values()
        if isinstance(u, dict) and u.get("id")
    }

    enriched_apps = []
    apps_by_status: Dict[str, int] = {}
    for a in applications_db:
        owner = user_by_id.get(a.get("userId"), {})
        status = a.get("status", "Draft")
        apps_by_status[status] = apps_by_status.get(status, 0) + 1
        enriched_apps.append({
            "id": a.get("id"),
            "productName": a.get("productName", ""),
            "productCategory": a.get("productCategory", ""),
            "standardCode": a.get("standardCode", ""),
            "version": a.get("version", 1),
            "status": status,
            "readinessScore": a.get("readinessScore", 0),
            "ownerName": owner.get("fullName") or a.get("applicantName") or "Unknown",
            "ownerEmail": owner.get("email") or a.get("applicantEmail") or "",
            "organisation": owner.get("organisation") or a.get("manufacturer") or "",
            "updatedAt": a.get("updatedAt"),
        })

    enriched_docs = []
    for d in documents_db:
        app_ref = app_by_id.get(str(d.get("applicationId", "")).lower(), {})
        owner = user_by_id.get(app_ref.get("userId"), {})
        enriched_docs.append({
            "id": d.get("id"),
            "applicationId": d.get("applicationId"),
            "requirementId": d.get("requirementId"),
            "name": d.get("name", ""),
            "fileName": d.get("fileName", ""),
            "status": d.get("status", "Uploaded"),
            "needsReReview": bool(d.get("needsReReview", False)),
            "uploadedAt": d.get("uploadedAt"),
            "verifiedBy": d.get("verifiedBy"),
            "verifiedAt": d.get("verifiedAt"),
            "reviewerNotes": d.get("reviewerNotes"),
            "productName": app_ref.get("productName", ""),
            "standardCode": app_ref.get("standardCode", ""),
            "ownerName": owner.get("fullName") or "Unknown",
            "ownerEmail": owner.get("email") or "",
        })

    sanitized_users = []
    active_users = 0
    suspended_users = 0
    for u in users_db.values():
        if not isinstance(u, dict):
            continue
        safe = sanitize_user(u)
        acct_status = safe.get("accountStatus") or "active"
        safe["accountStatus"] = acct_status
        if acct_status == "suspended":
            suspended_users += 1
        elif acct_status == "active":
            active_users += 1
        sanitized_users.append(safe)

    pending_docs = sum(
        1 for d in enriched_docs if d["status"] in {"Uploaded", "Under Review", "Resubmission Required"}
    )
    verified_docs = sum(1 for d in enriched_docs if d["status"] == "Verified")
    rejected_docs = sum(1 for d in enriched_docs if d["status"] == "Rejected")

    recent_users = sorted(
        sanitized_users,
        key=lambda u: str(u.get("createdAt") or ""),
        reverse=True,
    )[:5]
    recent_activity = list(reversed(activities_db[-10:]))

    system_health = {
        "backend": "healthy",
        "storageJsonExists": os.path.exists(STORAGE_FILE),
        "uploadsDirExists": os.path.isdir(APPLICANT_UPLOADS_DIR),
        "activeSessions": len(sessions_db),
        "api4xxCount": _api_error_stats["total4xx"],
        "api5xxCount": _api_error_stats["total5xx"],
    }

    return {
        "summary": {
            "totalUsers": len(sanitized_users),
            "activeUsers": active_users,
            "suspendedUsers": suspended_users,
            "totalApplications": len(enriched_apps),
            "applicationsByStatus": apps_by_status,
            "totalDocuments": len(enriched_docs),
            "pendingReviewDocuments": pending_docs,
            "verifiedDocuments": verified_docs,
            "rejectedDocuments": rejected_docs,
        },
        "recentUsers": recent_users,
        "recentActivity": recent_activity,
        "applications": enriched_apps,
        "documents": enriched_docs,
        "users": sanitized_users,
        "systemHealth": system_health,
        "cache": app_cache.stats(),
    }


@app.post("/api/admin/users/{user_id}/suspend")
def admin_suspend_user(
    user_id: str,
    payload: AdminSuspendRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_manufacturers")
    admin_user = current_user
    if user_id == admin_user.get("id"):
        raise HTTPException(status_code=400, detail="Administrators cannot suspend their own account.")

    target = users_db.get(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    if normalize_role(target) == "super_admin":
        active_supers = sum(
            1 for u in users_db.values()
            if isinstance(u, dict) and normalize_role(u) == "super_admin" and u.get("accountStatus", "active") == "active"
        )
        if active_supers <= 1:
            raise HTTPException(status_code=409, detail="Cannot suspend the last active Super Administrator.")

    prev_status = target.get("accountStatus") or "active"
    prev_suspended_at = target.get("suspendedAt")
    prev_suspended_by = target.get("suspendedBy")
    prev_reason = target.get("suspensionReason")
    revoked_sessions = {k: v for k, v in sessions_db.items() if v == user_id}

    reason = (payload.reason or "Suspended by administrator").strip()
    target["accountStatus"] = "suspended"
    target["suspendedAt"] = datetime.now(timezone.utc).isoformat()
    target["suspendedBy"] = admin_user.get("id")
    target["suspensionReason"] = reason
    for jti in revoked_sessions:
        sessions_db.pop(jti, None)

    audit_entry = None
    try:
        audit_entry = _record_audit_log(
            actor=admin_user,
            action="user_suspended",
            target_type="user",
            target_id=user_id,
            outcome="success",
            details={"reason": reason, "revokedSessions": len(revoked_sessions)},
        )
        save_state_strict()
    except HTTPException:
        target["accountStatus"] = prev_status
        target["suspendedAt"] = prev_suspended_at
        target["suspendedBy"] = prev_suspended_by
        target["suspensionReason"] = prev_reason
        sessions_db.update(revoked_sessions)
        if audit_entry and audit_logs_db and audit_logs_db[-1].get("id") == audit_entry["id"]:
            audit_logs_db.pop()
        raise
    except Exception:
        target["accountStatus"] = prev_status
        target["suspendedAt"] = prev_suspended_at
        target["suspendedBy"] = prev_suspended_by
        target["suspensionReason"] = prev_reason
        sessions_db.update(revoked_sessions)
        if audit_entry and audit_logs_db and audit_logs_db[-1].get("id") == audit_entry["id"]:
            audit_logs_db.pop()
        raise critical_persistence_error()

    return {"user": sanitize_user(target), "revokedSessions": len(revoked_sessions)}


@app.post("/api/admin/users/{user_id}/reactivate")
def admin_reactivate_user(
    user_id: str,
    payload: Optional[AdminReactivateRequest] = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_manufacturers")
    admin_user = current_user
    if registration_store.is_user_deleted(user_id):
        raise HTTPException(status_code=409, detail="Deleted accounts cannot be reactivated.")
    target = users_db.get(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    prev_status = target.get("accountStatus")
    prev_suspended_at = target.get("suspendedAt")
    prev_suspended_by = target.get("suspendedBy")
    prev_reason = target.get("suspensionReason")

    target["accountStatus"] = "active"
    target.pop("suspendedAt", None)
    target.pop("suspendedBy", None)
    target.pop("suspensionReason", None)

    audit_entry = None
    try:
        audit_entry = _record_audit_log(
            actor=admin_user,
            action="user_reactivated",
            target_type="user",
            target_id=user_id,
            outcome="success",
        )
        save_state_strict()
    except HTTPException:
        target["accountStatus"] = prev_status
        if prev_suspended_at:
            target["suspendedAt"] = prev_suspended_at
        if prev_suspended_by:
            target["suspendedBy"] = prev_suspended_by
        if prev_reason:
            target["suspensionReason"] = prev_reason
        if audit_entry and audit_logs_db and audit_logs_db[-1].get("id") == audit_entry["id"]:
            audit_logs_db.pop()
        raise
    except Exception:
        target["accountStatus"] = prev_status
        if prev_suspended_at:
            target["suspendedAt"] = prev_suspended_at
        if prev_suspended_by:
            target["suspendedBy"] = prev_suspended_by
        if prev_reason:
            target["suspensionReason"] = prev_reason
        if audit_entry and audit_logs_db and audit_logs_db[-1].get("id") == audit_entry["id"]:
            audit_logs_db.pop()
        raise critical_persistence_error()

    return {"user": sanitize_user(target)}


@app.post("/api/admin/users/{user_id}/role")
def admin_update_user_role(
    user_id: str,
    payload: AdminRoleUpdateRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    if user_id == admin_user.get("id"):
        raise HTTPException(status_code=400, detail="Administrators cannot modify their own role.")

    target = users_db.get(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    if _is_admin(target):
        raise HTTPException(status_code=403, detail="Cannot demote an administrator via this endpoint.")

    requested = (payload.role or "").strip().lower()
    if requested not in {"manufacturer", "reviewer"}:
        raise HTTPException(status_code=400, detail="Role must be either 'Manufacturer' or 'Reviewer'.")

    prev_role = target.get("role")
    prev_user_type = target.get("userType")
    target["role"] = requested
    target["userType"] = "Reviewer" if requested == "reviewer" else "Manufacturer"
    target["roleChangedBy"] = admin_user.get("id")
    target["roleChangedAt"] = datetime.now(timezone.utc).isoformat()

    audit_entry = None
    try:
        audit_entry = _record_audit_log(
            actor=admin_user,
            action="role_changed",
            target_type="user",
            target_id=user_id,
            outcome="success",
            details={"previousRole": prev_role or prev_user_type, "newRole": target["userType"]},
        )
        save_state_strict()
    except HTTPException:
        if prev_role is not None:
            target["role"] = prev_role
        else:
            target.pop("role", None)
        target["userType"] = prev_user_type
        if audit_entry and audit_logs_db and audit_logs_db[-1].get("id") == audit_entry["id"]:
            audit_logs_db.pop()
        raise
    except Exception:
        if prev_role is not None:
            target["role"] = prev_role
        else:
            target.pop("role", None)
        target["userType"] = prev_user_type
        if audit_entry and audit_logs_db and audit_logs_db[-1].get("id") == audit_entry["id"]:
            audit_logs_db.pop()
        raise critical_persistence_error()

    return {"user": sanitize_user(target)}


class AuditRetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retentionDays: int = Field(ge=1, le=3650)


@app.get("/api/admin/audit-logs")
def get_admin_audit_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    actor: Optional[str] = Query(None),
    role: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    result: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    if page == 1 and not any([actor, role, category, action, result, date_from, date_to, search]):
        _record_audit_log(
            actor=admin_user,
            action="audit_logs_viewed",
            target_type="audit_log",
            target_id="global",
            outcome="success",
            request=request,
        )
    return audit_store.query_events(
        page=page,
        page_size=page_size,
        actor=actor,
        role=role,
        category=category,
        action=action,
        result=result,
        date_from=date_from,
        date_to=date_to,
        search=search,
    )


@app.get("/api/admin/audit-logs/export")
def export_admin_audit_logs_csv(
    actor: Optional[str] = Query(None),
    role: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    result: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    _record_audit_log(
        actor=admin_user,
        action="audit_logs_exported",
        target_type="audit_log",
        target_id="csv",
        outcome="success",
        request=request,
        details={"category": category, "result": result},
    )
    csv_text = audit_store.export_csv(
        actor=actor,
        role=role,
        category=category,
        action=action,
        result=result,
        date_from=date_from,
        date_to=date_to,
        search=search,
    )
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="isense_audit_logs.csv"',
            "Cache-Control": "private, no-store",
        },
    )


@app.post("/api/admin/audit-logs/retention")
def purge_admin_audit_logs(
    payload: AuditRetentionRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    purged = audit_store.purge_expired(retention_days=payload.retentionDays)
    _record_audit_log(
        actor=admin_user,
        action="audit_retention_purged",
        target_type="audit_log",
        target_id=f"days:{payload.retentionDays}",
        outcome="success",
        request=request,
        details={"retentionDays": payload.retentionDays, "purgedCount": purged},
    )
    return {"purged": purged, "retentionDays": payload.retentionDays}


class PrivacyConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consentVersion: str = Field(min_length=1, max_length=32)
    policyVersion: str = Field(min_length=1, max_length=32)
    decision: str = Field(pattern="^(accepted_all|rejected_optional|customised)$")
    categories: Dict[str, bool]
    source: str = Field(pattern="^(banner|settings)$")


@app.post("/api/privacy/consent")
def record_privacy_consent(
    payload: PrivacyConsentRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    now_iso = datetime.now(timezone.utc).isoformat()
    consent_record = {
        "userId": current_user["id"],
        "consentVersion": payload.consentVersion,
        "policyVersion": payload.policyVersion,
        "decision": payload.decision,
        "categories": {
            "strictlyNecessary": True,
            "analytics": bool(payload.categories.get("analytics")),
            "functional": bool(payload.categories.get("functional")),
            "marketing": bool(payload.categories.get("marketing")),
        },
        "source": payload.source,
        "timestamp": now_iso,
        "withdrawnAt": now_iso if payload.decision == "rejected_optional" else None,
    }
    with state_lock:
        current_user["privacyConsent"] = consent_record
        save_state_strict()

    _record_audit_log(
        actor=current_user,
        action="cookie_consent_updated",
        target_type="privacy",
        target_id=current_user["id"],
        outcome="success",
        details={
            "consentVersion": payload.consentVersion,
            "policyVersion": payload.policyVersion,
            "decision": payload.decision,
            "categories": consent_record["categories"],
            "source": payload.source,
        },
    )
    return {"status": "recorded", "consent": consent_record}


@app.get("/api/privacy/consent")
def get_privacy_consent(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return current_user.get("privacyConsent") or {
        "userId": current_user["id"],
        "consentVersion": "1.0",
        "policyVersion": "2026-12-01",
        "decision": None,
        "categories": {"strictlyNecessary": True, "analytics": False, "functional": False, "marketing": False},
        "timestamp": None,
        "withdrawnAt": None,
    }


@app.get("/api/config/public")
def get_public_config():
    cached = app_cache.get("static_config", "public")
    if cached is not None:
        return cached
    cfg = {
        "policyVersion": "2026-12-01",
        "consentVersion": "1.0",
        "maxUploadSizeMb": 15,
        "allowedUploadExtensions": [".pdf", ".jpg", ".jpeg", ".png"],
    }
    app_cache.set("static_config", "public", cfg)
    return cfg


@app.post("/api/admin/cache/clear")
def clear_admin_cache(
    namespace: Optional[str] = Query(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    allowed_ns = {None, "all", "bis_search", "autocomplete", "regulatory_ref", "static_config"}
    if namespace not in allowed_ns:
        raise HTTPException(status_code=400, detail="Invalid cache namespace.")
    cleared = app_cache.clear(namespace=namespace)
    _record_audit_log(
        actor=admin_user,
        action="cache_cleared",
        target_type="cache",
        target_id=namespace or "all",
        outcome="success",
        details={"clearedEntries": cleared},
    )
    save_state()
    return {
        "cleared": cleared,
        "cache": app_cache.stats(),
    }


class AuditExportRequest(BaseModel):
    eventCategory: str = Field(default="BUSINESS", pattern="^(BUSINESS|SECURITY)$")
    eventType: Optional[str] = None
    severity: Optional[str] = None
    outcome: Optional[str] = None
    actorId: Optional[str] = None
    applicationId: Optional[str] = None
    documentId: Optional[str] = None
    dateFrom: Optional[str] = None
    dateTo: Optional[str] = None


@app.get("/api/admin/audit/business")
def get_admin_business_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    event_type: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    outcome: Optional[str] = Query(None),
    actor_id: Optional[str] = Query(None),
    application_id: Optional[str] = Query(None),
    document_id: Optional[str] = Query(None),
    event_id: Optional[str] = Query(None),
    correlation_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    role = normalize_role(current_user)
    if role not in {"admin", "security_admin", "super_admin", "reviewer"}:
        raise HTTPException(status_code=403, detail="Reviewer or administrator permissions required.")
    allowed_targets = ["document", "application", "requirement"] if role == "reviewer" else None
    assigned_apps = (
        list(current_user["assignedApplications"])
        if role == "reviewer" and isinstance(current_user.get("assignedApplications"), list)
        else None
    )
    return central_audit_service.query_events(
        event_category="BUSINESS",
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
        allowed_target_types=allowed_targets,
        allowed_application_ids=assigned_apps,
    )


@app.get("/api/admin/audit/security")
def get_admin_security_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    event_type: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    outcome: Optional[str] = Query(None),
    actor_id: Optional[str] = Query(None),
    event_id: Optional[str] = Query(None),
    correlation_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_admin(current_user)
    return central_audit_service.query_events(
        event_category="SECURITY",
        page=page,
        page_size=page_size,
        actor_id=actor_id,
        event_type=event_type,
        severity=severity,
        outcome=outcome,
        event_id=event_id,
        correlation_id=correlation_id,
        date_from=date_from,
        date_to=date_to,
    )


@app.get("/api/admin/audit/events/{event_id}")
def get_audit_event_detail(
    event_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    ev = central_audit_service.get_event_by_id(event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Audit event not found.")
    if _is_admin(current_user):
        return ev
    role = normalize_role(current_user)
    if ev.get("eventCategory") == "SECURITY":
        raise HTTPException(status_code=403, detail="Administrator permissions required for security events.")
    if role == "reviewer" and ev.get("targetType") in {"document", "application", "requirement"}:
        assigned = current_user.get("assignedApplications")
        if isinstance(assigned, list) and ev.get("applicationId") not in assigned:
            raise HTTPException(status_code=403, detail="Reviewer is not assigned to this application.")
        return ev
    if ev.get("actorId") == current_user.get("id"):
        return ev
    raise HTTPException(status_code=403, detail="Access denied to this audit event.")


@app.get("/api/admin/audit/integrity")
def verify_admin_audit_integrity(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_admin(current_user)
    return central_audit_service.verify_integrity()


@app.get("/api/admin/audit/alerts")
def get_admin_security_alerts(
    limit: int = Query(50, ge=1, le=200),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_admin(current_user)
    return {"alerts": central_audit_service.list_alerts(limit=limit)}


@app.post("/api/admin/audit/export")
def export_admin_audit_csv_v2(
    payload: AuditExportRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    _record_audit_log(
        actor=admin_user,
        action="audit_logs_exported",
        target_type="audit_log",
        target_id=payload.eventCategory.lower(),
        outcome="success",
        request=request,
        details={"eventCategory": payload.eventCategory},
    )
    csv_text = central_audit_service.export_csv(
        event_category=payload.eventCategory,
        event_type=payload.eventType,
        severity=payload.severity,
        outcome=payload.outcome,
        actor_id=payload.actorId,
        application_id=payload.applicationId,
        document_id=payload.documentId,
        date_from=payload.dateFrom,
        date_to=payload.dateTo,
    )
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="isense_{payload.eventCategory.lower()}_audit.csv"',
            "Cache-Control": "private, no-store",
        },
    )


@app.get("/api/audit/my-activity")
def get_my_business_activity(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    application_id: Optional[str] = Query(None),
    document_id: Optional[str] = Query(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return central_audit_service.query_events(
        event_category="BUSINESS",
        page=page,
        page_size=page_size,
        actor_id=current_user.get("id"),
        application_id=application_id,
        document_id=document_id,
    )


class LegalHoldRequest(BaseModel):
    targetType: str = Field(pattern="^(application|user|event)$")
    targetId: str
    reason: str


class RetentionEnforceRequest(BaseModel):
    eventCategory: str = Field(default="BUSINESS", pattern="^(BUSINESS|SECURITY)$")
    retentionDays: Optional[int] = None
    dryRun: bool = True


@app.post("/api/admin/audit/legal-holds")
def create_legal_hold(
    payload: LegalHoldRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    try:
        hold = central_audit_service.place_legal_hold(
            target_type=payload.targetType,
            target_id=payload.targetId,
            reason=payload.reason,
            placed_by=admin_user["id"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    _record_audit_log(
        actor=admin_user,
        action="legal_hold_placed",
        target_type="legal_hold",
        target_id=hold["id"],
        outcome="success",
        request=request,
        details={"holdTargetType": payload.targetType, "holdTargetId": payload.targetId},
    )
    return hold


@app.get("/api/admin/audit/legal-holds")
def list_legal_holds(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_admin(current_user)
    return {"holds": central_audit_service.list_legal_holds(active_only=True)}


@app.delete("/api/admin/audit/legal-holds/{hold_id}")
def release_legal_hold(
    hold_id: str,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    released = central_audit_service.release_legal_hold(hold_id)
    if not released:
        raise HTTPException(status_code=404, detail="Active legal hold not found.")
    _record_audit_log(
        actor=admin_user,
        action="legal_hold_released",
        target_type="legal_hold",
        target_id=hold_id,
        outcome="success",
        request=request,
    )
    return {"released": True, "holdId": hold_id}


@app.post("/api/admin/audit/retention/enforce")
def enforce_audit_retention(
    payload: RetentionEnforceRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    admin_user = _require_admin(current_user)
    try:
        result = central_audit_service.enforce_retention(
            event_category=payload.eventCategory,
            retention_days=payload.retentionDays,
            dry_run=payload.dryRun,
            actor_id=admin_user["id"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    _record_audit_log(
        actor=admin_user,
        action="audit_retention_executed",
        target_type="audit_log",
        target_id=payload.eventCategory.lower(),
        outcome="success",
        request=request,
        details=result,
    )
    return result


# ==============================================================================
# Stage 2.12: Centralised Admin Operations & Platform Management APIs
# ==============================================================================


class AdminAssignmentCreateRequest(BaseModel):
    reviewerId: str
    applicationId: str
    note: Optional[str] = None


class AdminAssignmentUpdateRequest(BaseModel):
    reviewerId: str
    note: Optional[str] = None


class AdminGranularRoleRequest(BaseModel):
    role: str
    reason: str
    confirmed: bool = False


class RegulatorySourceCreateRequest(BaseModel):
    sourceId: Optional[str] = None
    documentTitle: str
    documentCategory: str = "regulatory_standard"
    officialSourceUrl: Optional[str] = None
    issuingAuthority: Optional[str] = "Bureau of Indian Standards (BIS)"
    standardOrQcoRef: Optional[str] = None
    publicationDate: Optional[str] = None
    effectiveDate: Optional[str] = None
    lastVerifiedDate: Optional[str] = None
    relevanceValidated: bool = False
    regulatoryTextValidated: bool = False
    version: str = "1.0"
    active: bool = True
    schemes: Optional[List[str]] = None
    reason: str


class RegulatorySourceUpdateRequest(BaseModel):
    documentTitle: Optional[str] = None
    officialSourceUrl: Optional[str] = None
    issuingAuthority: Optional[str] = None
    standardOrQcoRef: Optional[str] = None
    publicationDate: Optional[str] = None
    effectiveDate: Optional[str] = None
    lastVerifiedDate: Optional[str] = None
    relevanceValidated: Optional[bool] = None
    regulatoryTextValidated: Optional[bool] = None
    version: Optional[str] = None
    active: Optional[bool] = None
    supersededBy: Optional[str] = None
    schemes: Optional[List[str]] = None
    reason: str


class RegulatorySchemeUpdateRequest(BaseModel):
    active: Optional[bool] = None
    airConditional: Optional[str] = None
    reason: str


class AlertNoteRequest(BaseModel):
    note: Optional[str] = None
    expectedVersion: Optional[int] = None


class AlertAssignRequest(BaseModel):
    assignedTo: str
    note: Optional[str] = None
    expectedVersion: Optional[int] = None


class AlertResolveRequest(BaseModel):
    note: str
    expectedVersion: Optional[int] = None


class AlertNotifyRequest(BaseModel):
    recipientEmail: str


class ApplicationReEvaluateRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=300)


def _sync_reviewer_assigned_apps(reviewer_id: str) -> None:
    rev = users_db.get(reviewer_id)
    if not rev:
        return
    rev["assignedApplications"] = [
        a["applicationId"]
        for a in reviewer_assignments_db
        if a.get("reviewerId") == reviewer_id and a.get("status") == "active"
    ]


@app.get("/api/admin/dashboard")
def admin_operations_dashboard(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="Administrator privileges required.")

    users_list = [u for u in users_db.values() if isinstance(u, dict)]
    manufacturers = [u for u in users_list if normalize_role(u) == "manufacturer"]
    reviewers = [u for u in users_list if normalize_role(u) == "reviewer"]
    foreign_mfgs = [
        u for u in manufacturers
        if (u.get("countryOfManufacture") or u.get("applicantCountry") or "India").strip().lower() not in {"india", "in", ""}
    ]
    indian_mfgs = [u for u in manufacturers if u not in foreign_mfgs]

    apps_awaiting = sum(1 for a in applications_db if a.get("status") in {"Documents Pending", "In Progress"})
    apps_under_review = sum(
        1 for a in applications_db
        if any(
            d.get("applicationId") == a.get("id") and d.get("status") in {"Uploaded", "Under Review"}
            for d in documents_db
        )
    )
    docs_awaiting = sum(1 for d in documents_db if d.get("status") in {"Uploaded", "Under Review", "Under Validation"})
    docs_correction = sum(
        1 for d in documents_db
        if d.get("status") in {"Rejected", "Resubmission Required"}
        or d.get("validationStatus") in {"ACTION_REQUIRED", "REJECTED_AS_UNSUITABLE", "EXTRACTION_FAILED"}
    )
    open_alerts = [a for a in central_audit_service.list_alerts(limit=100) if a.get("status") != "RESOLVED"]
    recent_admin = central_audit_service.query_events(event_category="BUSINESS", page=1, page_size=8)["events"]

    return {
        "metrics": {
            "totalManufacturers": len(manufacturers),
            "activeManufacturers": sum(1 for u in manufacturers if u.get("accountStatus", "active") == "active"),
            "suspendedAccounts": sum(1 for u in users_list if u.get("accountStatus") == "suspended"),
            "foreignManufacturers": len(foreign_mfgs),
            "indianManufacturers": len(indian_mfgs),
            "totalReviewers": len(reviewers),
            "activeReviewers": sum(1 for u in reviewers if u.get("accountStatus", "active") == "active"),
            "applicationsAwaitingReview": apps_awaiting,
            "applicationsUnderReview": apps_under_review,
            "documentsAwaitingVerification": docs_awaiting,
            "documentsRequiringCorrection": docs_correction,
            "securityAlertsRequiringAttention": len(open_alerts),
        },
        "recentAdminActivities": recent_admin,
        "systemHealth": {
            "backend": "operational",
            "auditDb": "operational" if central_audit_service.verify_integrity().get("valid") else "degraded",
            "openSecurityAlerts": len(open_alerts),
        },
    }


@app.get("/api/admin/users")
def admin_list_users(
    search: Optional[str] = Query(None),
    role: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    country: Optional[str] = Query(None),
    origin: Optional[str] = Query(None),
    verified: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_manufacturers")
    items = []
    q = (search or "").strip().lower()
    for u in users_db.values():
        if not isinstance(u, dict):
            continue
        norm_r = normalize_role(u)
        acc_status = u.get("accountStatus", "active")
        u_country = (u.get("countryOfManufacture") or u.get("applicantCountry") or "India").strip()
        is_foreign = u_country.lower() not in {"india", "in", ""}
        is_ver = bool(u.get("emailVerified", True) and u.get("whatsappVerified", True))

        if role and role.lower() != "all" and norm_r != role.lower():
            continue
        if status and status.lower() != "all" and acc_status != status.lower():
            continue
        if country and country.lower() != "all" and u_country.lower() != country.lower():
            continue
        if origin == "foreign" and not is_foreign:
            continue
        if origin == "indian" and is_foreign:
            continue
        if verified == "verified" and not is_ver:
            continue
        if verified == "unverified" and is_ver:
            continue
        if q and not any(q in str(u.get(f, "")).lower() for f in ("id", "fullName", "email", "organisation")):
            continue

        uid = u.get("id")
        app_count = sum(1 for a in applications_db if a.get("userId") == uid)
        items.append({
            **sanitize_user(u),
            "canonicalRole": norm_r,
            "country": u_country,
            "isForeignManufacturer": is_foreign,
            "applicationCount": app_count,
            "activeSessions": sum(1 for v in sessions_db.values() if v == uid),
        })

    total = len(items)
    start = (page - 1) * page_size
    return {
        "users": items[start:start + page_size],
        "total": total,
        "page": page,
        "pageSize": page_size,
        "totalPages": max(1, (total + page_size - 1) // page_size),
    }


@app.get("/api/admin/users/{user_id}")
def admin_get_user_detail(
    user_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_manufacturers")
    u = users_db.get(user_id)
    if not u:
        raise HTTPException(status_code=404, detail="User not found.")
    user_apps = [a for a in applications_db if a.get("userId") == user_id]
    audit = central_audit_service.query_events(event_category="BUSINESS", actor_id=user_id, page=1, page_size=20)["events"]
    return {
        "user": sanitize_user(u),
        "canonicalRole": normalize_role(u),
        "activeSessions": sum(1 for v in sessions_db.values() if v == user_id),
        "applications": user_apps,
        "recentAudit": audit,
    }


@app.post("/api/admin/users/{user_id}/revoke-sessions")
def admin_revoke_user_sessions(
    user_id: str,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_manufacturers")
    u = users_db.get(user_id)
    if not u:
        raise HTTPException(status_code=404, detail="User not found.")
    revoked = {k: v for k, v in sessions_db.items() if v == user_id}
    with state_lock:
        for k in revoked:
            sessions_db.pop(k, None)
        try:
            _record_audit_log(
                actor=current_user,
                action="other_sessions_revoked",
                target_type="user",
                target_id=user_id,
                outcome="success",
                request=request,
                details={"revokedSessions": len(revoked)},
            )
            save_state_strict()
        except HTTPException:
            sessions_db.update(revoked)
            raise
        except Exception:
            sessions_db.update(revoked)
            raise critical_persistence_error()
    return {"revokedSessions": len(revoked), "userId": user_id}


@app.get("/api/admin/reviewers")
def admin_list_reviewers(
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_reviewers")
    q = (search or "").strip().lower()
    reviewers = []
    for u in users_db.values():
        if not isinstance(u, dict) or normalize_role(u) != "reviewer":
            continue
        acc_status = u.get("accountStatus", "active")
        if status and status.lower() != "all" and acc_status != status.lower():
            continue
        if q and not any(q in str(u.get(f, "")).lower() for f in ("id", "fullName", "email")):
            continue
        rid = u.get("id")
        active_assigns = [a for a in reviewer_assignments_db if a.get("reviewerId") == rid and a.get("status") == "active"]
        assigned_app_ids = {a["applicationId"] for a in active_assigns}
        completed_reviews = sum(
            1 for d in documents_db
            if d.get("verifiedBy") == rid and d.get("status") in {"Verified", "Rejected"}
        )
        pending_reviews = sum(
            1 for d in documents_db
            if d.get("applicationId") in assigned_app_ids and d.get("status") in {"Uploaded", "Under Review"}
        )
        reviewers.append({
            **sanitize_user(u),
            "activeAssignments": len(active_assigns),
            "completedReviews": completed_reviews,
            "pendingReviews": pending_reviews,
            "assignments": active_assigns,
        })
    return {"reviewers": reviewers, "assignments": reviewer_assignments_db}


@app.get("/api/admin/reviewers/{reviewer_id}/workload")
def admin_reviewer_workload(
    reviewer_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_reviewers")
    rev = users_db.get(reviewer_id)
    if not rev or normalize_role(rev) != "reviewer":
        raise HTTPException(status_code=404, detail="Reviewer not found.")
    active_assigns = [a for a in reviewer_assignments_db if a.get("reviewerId") == reviewer_id and a.get("status") == "active"]
    app_ids = {a["applicationId"] for a in active_assigns}
    assigned_apps = [a for a in applications_db if a.get("id") in app_ids]
    activity = central_audit_service.query_events(event_category="BUSINESS", actor_id=reviewer_id, page=1, page_size=25)["events"]
    return {
        "reviewer": sanitize_user(rev),
        "assignments": active_assigns,
        "applications": assigned_apps,
        "recentActivity": activity,
    }


@app.post("/api/admin/assignments")
async def admin_create_assignment(
    payload: AdminAssignmentCreateRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "assign_applications")
    rev = users_db.get(payload.reviewerId)
    if not rev or normalize_role(rev) != "reviewer":
        raise HTTPException(status_code=404, detail="Reviewer not found.")
    if rev.get("accountStatus", "active") != "active":
        raise HTTPException(status_code=400, detail="Cannot assign applications to a suspended or inactive reviewer.")
    app_obj = next((a for a in applications_db if a.get("id") == payload.applicationId), None)
    if not app_obj:
        raise HTTPException(status_code=404, detail="Application not found.")
    if app_obj.get("userId") == payload.reviewerId:
        raise HTTPException(status_code=400, detail="Reviewer cannot be assigned to their own application.")
    if any(
        a.get("reviewerId") == payload.reviewerId and a.get("applicationId") == payload.applicationId and a.get("status") == "active"
        for a in reviewer_assignments_db
    ):
        raise HTTPException(status_code=409, detail="This reviewer is already actively assigned to this application.")

    assignment = {
        "id": f"asg-{uuid.uuid4().hex[:8]}",
        "reviewerId": payload.reviewerId,
        "applicationId": payload.applicationId,
        "assignedBy": current_user.get("id"),
        "assignedAt": datetime.now(timezone.utc).isoformat(),
        "status": "active",
        "note": (payload.note or "").strip()[:300] or None,
    }
    with state_lock:
        reviewer_assignments_db.insert(0, assignment)
        _sync_reviewer_assigned_apps(payload.reviewerId)
        try:
            _record_audit_log(
                actor=current_user,
                action="reviewer_assigned",
                target_type="application",
                target_id=payload.applicationId,
                outcome="success",
                request=request,
                details={"applicationId": payload.applicationId, "reviewerId": payload.reviewerId, "assignmentId": assignment["id"]},
            )
            save_state_strict()
        except Exception:
            reviewer_assignments_db[:] = [a for a in reviewer_assignments_db if a.get("id") != assignment["id"]]
            _sync_reviewer_assigned_apps(payload.reviewerId)
            raise critical_persistence_error()
    assign_notif = _emit_user_notification(
        recipient_user_id=payload.reviewerId,
        event_type="application_assigned",
        title="New application assigned for review",
        message=f"Application {payload.applicationId} ({app_obj.get('productName', 'Product')}) has been assigned to you for review.",
        link_url=f"/reviewer/applications/{payload.applicationId}",
        idempotency_key=f"asg-{assignment['id']}-{payload.reviewerId}",
        application_id=payload.applicationId,
    )
    if assign_notif:
        await broadcaster.broadcast("notification_created", {"userId": payload.reviewerId, "notification": assign_notif})
    return assignment


@app.patch("/api/admin/assignments/{assignment_id}")
async def admin_reassign_assignment(
    assignment_id: str,
    payload: AdminAssignmentUpdateRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "assign_applications")
    existing = next((a for a in reviewer_assignments_db if a.get("id") == assignment_id and a.get("status") == "active"), None)
    if not existing:
        raise HTTPException(status_code=404, detail="Active assignment not found.")
    new_rev = users_db.get(payload.reviewerId)
    if not new_rev or normalize_role(new_rev) != "reviewer" or new_rev.get("accountStatus", "active") != "active":
        raise HTTPException(status_code=400, detail="Target reviewer must be active.")
    app_id = existing["applicationId"]
    old_rev_id = existing["reviewerId"]
    if old_rev_id == payload.reviewerId:
        raise HTTPException(status_code=400, detail="Application is already assigned to this reviewer.")

    new_assignment = {
        "id": f"asg-{uuid.uuid4().hex[:8]}",
        "reviewerId": payload.reviewerId,
        "applicationId": app_id,
        "assignedBy": current_user.get("id"),
        "assignedAt": datetime.now(timezone.utc).isoformat(),
        "status": "active",
        "reassignedFrom": assignment_id,
        "note": (payload.note or "").strip()[:300] or None,
    }
    with state_lock:
        prev_status = existing.get("status")
        prev_ended = existing.get("endedAt")
        existing["status"] = "reassigned"
        existing["endedAt"] = datetime.now(timezone.utc).isoformat()
        reviewer_assignments_db.insert(0, new_assignment)
        _sync_reviewer_assigned_apps(old_rev_id)
        _sync_reviewer_assigned_apps(payload.reviewerId)
        try:
            _record_audit_log(
                actor=current_user,
                action="reviewer_reassigned",
                target_type="application",
                target_id=app_id,
                outcome="success",
                request=request,
                details={"applicationId": app_id, "previousReviewerId": old_rev_id, "newReviewerId": payload.reviewerId},
            )
            save_state_strict()
        except Exception:
            existing["status"] = prev_status
            if prev_ended is None:
                existing.pop("endedAt", None)
            else:
                existing["endedAt"] = prev_ended
            reviewer_assignments_db[:] = [a for a in reviewer_assignments_db if a.get("id") != new_assignment["id"]]
            _sync_reviewer_assigned_apps(old_rev_id)
            _sync_reviewer_assigned_apps(payload.reviewerId)
            raise critical_persistence_error()
    new_notif = _emit_user_notification(
        recipient_user_id=payload.reviewerId,
        event_type="application_reassigned_to_you",
        title="Application assigned to you",
        message=f"Application {app_id} has been assigned to your review queue.",
        link_url=f"/reviewer/applications/{app_id}",
        idempotency_key=f"reasg-new-{new_assignment['id']}-{payload.reviewerId}",
        application_id=app_id,
    )
    if new_notif:
        await broadcaster.broadcast("notification_created", {"userId": payload.reviewerId, "notification": new_notif})
    old_notif = _emit_user_notification(
        recipient_user_id=old_rev_id,
        event_type="application_removed_from_queue",
        title="Application removed from your review queue",
        message=f"Application {app_id} has been reassigned to another reviewer.",
        link_url="/reviewer",
        idempotency_key=f"reasg-old-{new_assignment['id']}-{old_rev_id}",
        application_id=app_id,
    )
    if old_notif:
        await broadcaster.broadcast("notification_created", {"userId": old_rev_id, "notification": old_notif})
    return new_assignment


@app.delete("/api/admin/assignments/{assignment_id}")
def admin_remove_assignment(
    assignment_id: str,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "assign_applications")
    existing = next((a for a in reviewer_assignments_db if a.get("id") == assignment_id and a.get("status") == "active"), None)
    if not existing:
        raise HTTPException(status_code=404, detail="Active assignment not found.")
    with state_lock:
        prev_status = existing.get("status")
        prev_ended = existing.get("endedAt")
        existing["status"] = "removed"
        existing["endedAt"] = datetime.now(timezone.utc).isoformat()
        _sync_reviewer_assigned_apps(existing["reviewerId"])
        try:
            _record_audit_log(
                actor=current_user,
                action="reviewer_assignment_removed",
                target_type="application",
                target_id=existing["applicationId"],
                outcome="success",
                request=request,
                details={"applicationId": existing["applicationId"], "reviewerId": existing["reviewerId"], "assignmentId": assignment_id},
            )
            save_state_strict()
        except Exception:
            existing["status"] = prev_status
            if prev_ended is None:
                existing.pop("endedAt", None)
            else:
                existing["endedAt"] = prev_ended
            _sync_reviewer_assigned_apps(existing["reviewerId"])
            raise critical_persistence_error()
    return {"removed": True, "assignmentId": assignment_id}


class ReviewerDocumentDecisionRequest(BaseModel):
    decision: str
    remarks: Optional[str] = None


@app.get("/api/notifications")
def list_my_notifications(
    limit: int = Query(30, ge=1, le=100),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid = current_user["id"]
    if get_database_url():
        with get_db() as pg_session:
            return PostgresRepository.list_user_notifications_tx(pg_session, recipient_user_id=uid, limit=limit)
    mine = [n for n in _in_memory_user_notifications if n.get("recipientUserId") == uid]
    unread = sum(1 for n in mine if not n.get("isRead"))
    return {"notifications": mine[:limit], "unreadCount": unread}


@app.post("/api/notifications/{notification_id}/read")
def mark_my_notification_read(
    notification_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid = current_user["id"]
    if get_database_url():
        try:
            with get_db() as pg_session:
                notif = PostgresRepository.mark_user_notification_read_tx(
                    pg_session, recipient_user_id=uid, notification_id=notification_id
                )
        except PermissionError:
            raise HTTPException(status_code=403, detail="Access denied to this notification.")
        if not notif:
            raise HTTPException(status_code=404, detail="Notification not found.")
        return notif
    target = next((n for n in _in_memory_user_notifications if n.get("id") == notification_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Notification not found.")
    if target.get("recipientUserId") != uid:
        raise HTTPException(status_code=403, detail="Access denied to this notification.")
    if not target.get("isRead"):
        target["isRead"] = True
        target["readAt"] = datetime.now(timezone.utc).isoformat()
    return target


@app.post("/api/notifications/read-all")
def mark_all_my_notifications_read(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    uid = current_user["id"]
    if get_database_url():
        with get_db() as pg_session:
            updated = PostgresRepository.mark_all_user_notifications_read_tx(pg_session, recipient_user_id=uid)
        return {"markedRead": updated}


class PushSubscriptionRequest(BaseModel):
    endpoint: str
    keys: Dict[str, str]
    userAgent: Optional[str] = None


class PushSubscriptionDeleteRequest(BaseModel):
    endpoint: Optional[str] = None


@app.get("/api/notifications/capabilities")
def get_my_notification_capabilities(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return get_channel_capabilities()


@app.post("/api/notifications/push-subscriptions")
def register_push_subscription(
    payload: PushSubscriptionRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    endpoint = (payload.endpoint or "").strip()
    p256dh = (payload.keys.get("p256dh") or "").strip()
    auth_key = (payload.keys.get("auth") or "").strip()
    if not endpoint.startswith("https://") or not p256dh or not auth_key:
        raise HTTPException(status_code=422, detail="Invalid Web Push subscription payload.")
    if not get_database_url():
        raise HTTPException(status_code=503, detail="Database persistence required for push subscriptions.")
    with get_rls_db(current_user["id"], normalize_role(current_user)) as pg_session:
        sub = PostgresRepository.upsert_push_subscription_tx(
            pg_session,
            user_id=current_user["id"],
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth_key,
            user_agent=payload.userAgent or request.headers.get("user-agent"),
        )
    return {"subscription": {"id": sub["id"], "active": sub["active"], "lastSeenAt": sub["lastSeenAt"]}}


@app.delete("/api/notifications/push-subscriptions")
def remove_push_subscription(
    endpoint: Optional[str] = Query(default=None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not get_database_url():
        return {"deactivated": 0}
    with get_rls_db(current_user["id"], normalize_role(current_user)) as pg_session:
        count = PostgresRepository.deactivate_push_subscription_tx(
            pg_session,
            user_id=current_user["id"],
            endpoint=endpoint,
        )
    return {"deactivated": count}


@app.get("/api/admin/notifications/deliveries")
def admin_list_notification_deliveries(
    channel: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    recipientUserId: Optional[str] = Query(default=None),
    limit: int = Query(50, ge=1, le=200),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    if not get_database_url():
        return {"deliveries": [], "capabilities": get_channel_capabilities()}
    with get_rls_db(current_user["id"], normalize_role(current_user)) as pg_session:
        rows = PostgresRepository.list_deliveries_admin_tx(
            pg_session,
            channel=channel,
            status=status,
            recipient_user_id=recipientUserId,
            limit=limit,
        )
    safe_rows = [
        {
            "id": r["id"],
            "notificationId": r["notificationId"],
            "recipientUserId": r["recipientUserId"],
            "eventId": r["eventId"],
            "eventType": r["eventType"],
            "priority": r["priority"],
            "channel": r["channel"],
            "status": r["status"],
            "attemptCount": r["attemptCount"],
            "maxAttempts": r["maxAttempts"],
            "nextRetryAt": r["nextRetryAt"],
            "lastAttemptAt": r["lastAttemptAt"],
            "providerRef": r["providerRef"],
            "providerResponseCategory": r["providerResponseCategory"],
            "failureCategory": r["failureCategory"],
            "errorSummary": r["errorSummary"],
            "createdAt": r["createdAt"],
            "updatedAt": r["updatedAt"],
        }
        for r in rows
    ]
    return {"deliveries": safe_rows, "capabilities": get_channel_capabilities()}


async def _notification_delivery_loop():
    while True:
        try:
            await process_pending_deliveries(email_sender=send_transactional_email, batch_size=25)
        except Exception:
            logger.exception("Notification delivery worker iteration failed")
        await asyncio.sleep(15)


@app.on_event("startup")
async def _start_notification_delivery_worker():
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    asyncio.create_task(_notification_delivery_loop())
    now_iso = datetime.now(timezone.utc).isoformat()
    updated = 0
    for n in _in_memory_user_notifications:
        if n.get("recipientUserId") == uid and not n.get("isRead"):
            n["isRead"] = True
            n["readAt"] = now_iso
            updated += 1
    return {"markedRead": updated}


class PushSubscriptionRequest(BaseModel):
    endpoint: str
    keys: Dict[str, str]
    userAgent: Optional[str] = None


class PushSubscriptionDeleteRequest(BaseModel):
    endpoint: Optional[str] = None


@app.get("/api/notifications/capabilities")
def get_my_notification_capabilities(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return get_channel_capabilities()


@app.post("/api/notifications/push-subscriptions")
def register_push_subscription(
    payload: PushSubscriptionRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    endpoint = (payload.endpoint or "").strip()
    p256dh = (payload.keys.get("p256dh") or "").strip()
    auth_key = (payload.keys.get("auth") or "").strip()
    if not endpoint.startswith("https://") or not p256dh or not auth_key:
        raise HTTPException(status_code=422, detail="Invalid Web Push subscription payload.")
    if not get_database_url():
        raise HTTPException(status_code=503, detail="Database persistence required for push subscriptions.")
    with get_rls_db(current_user["id"], normalize_role(current_user)) as pg_session:
        sub = PostgresRepository.upsert_push_subscription_tx(
            pg_session,
            user_id=current_user["id"],
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth_key,
            user_agent=payload.userAgent or request.headers.get("user-agent"),
        )
    return {"subscription": {"id": sub["id"], "active": sub["active"], "lastSeenAt": sub["lastSeenAt"]}}


@app.delete("/api/notifications/push-subscriptions")
def remove_push_subscription(
    endpoint: Optional[str] = Query(default=None),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not get_database_url():
        return {"deactivated": 0}
    with get_rls_db(current_user["id"], normalize_role(current_user)) as pg_session:
        count = PostgresRepository.deactivate_push_subscription_tx(
            pg_session,
            user_id=current_user["id"],
            endpoint=endpoint,
        )
    return {"deactivated": count}


@app.get("/api/admin/notifications/deliveries")
def admin_list_notification_deliveries(
    channel: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    recipientUserId: Optional[str] = Query(default=None),
    limit: int = Query(50, ge=1, le=200),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    if not get_database_url():
        return {"deliveries": [], "capabilities": get_channel_capabilities()}
    with get_rls_db(current_user["id"], normalize_role(current_user)) as pg_session:
        rows = PostgresRepository.list_deliveries_admin_tx(
            pg_session,
            channel=channel,
            status=status,
            recipient_user_id=recipientUserId,
            limit=limit,
        )
    safe_rows = [
        {
            "id": r["id"],
            "notificationId": r["notificationId"],
            "recipientUserId": r["recipientUserId"],
            "eventId": r["eventId"],
            "eventType": r["eventType"],
            "priority": r["priority"],
            "channel": r["channel"],
            "status": r["status"],
            "attemptCount": r["attemptCount"],
            "maxAttempts": r["maxAttempts"],
            "nextRetryAt": r["nextRetryAt"],
            "lastAttemptAt": r["lastAttemptAt"],
            "providerRef": r["providerRef"],
            "providerResponseCategory": r["providerResponseCategory"],
            "failureCategory": r["failureCategory"],
            "errorSummary": r["errorSummary"],
            "createdAt": r["createdAt"],
            "updatedAt": r["updatedAt"],
        }
        for r in rows
    ]
    return {"deliveries": safe_rows, "capabilities": get_channel_capabilities()}


async def _notification_delivery_loop():
    while True:
        try:
            await process_pending_deliveries(email_sender=send_transactional_email, batch_size=25)
        except Exception:
            logger.exception("Notification delivery worker iteration failed")
        await asyncio.sleep(15)


@app.on_event("startup")
async def _start_notification_delivery_worker():
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    asyncio.create_task(_notification_delivery_loop())


def _compute_app_review_summary(app_obj: Dict[str, Any]) -> Dict[str, Any]:
    app_id = app_obj.get("id", "")
    active_docs = [
        d for d in documents_db
        if (d.get("applicationId") or "").lower() == app_id.lower() and d.get("status") != "Replaced"
    ]
    reqs = requirements_db.get(app_id, [])
    mandatory_reqs = [r for r in reqs if r.get("required", True)]
    pending_docs = [d for d in active_docs if d.get("status") in {"Uploaded", "Under Review", "Under Validation"}]
    changes_docs = [d for d in active_docs if d.get("status") in {"Rejected", "Resubmission Required"}]
    verified_docs = [d for d in active_docs if d.get("status") == "Verified"]
    pending_mandatory = [r for r in mandatory_reqs if r.get("verificationStatus") != "VERIFIED" and r.get("status") != "completed"]

    if changes_docs:
        rev_status = "Changes Requested"
    elif active_docs and len(verified_docs) == len(active_docs) and len(pending_mandatory) == 0:
        rev_status = "Review Completed"
    elif verified_docs or any(d.get("status") == "Under Review" for d in active_docs):
        rev_status = "In Progress"
    else:
        rev_status = "Pending Review"

    return {
        "submittedDocumentsCount": len(active_docs),
        "pendingReviewsCount": len(pending_docs),
        "changesRequestedCount": len(changes_docs),
        "verifiedDocumentsCount": len(verified_docs),
        "reviewStatus": rev_status,
        "allMandatoryCompleted": len(pending_mandatory) == 0,
    }


def _require_reviewer_or_admin(current_user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not _is_authorised_reviewer(current_user):
        raise HTTPException(status_code=403, detail="Reviewer or administrator permissions required.")
    return current_user


@app.get("/api/reviewer/applications")
def get_reviewer_applications(
    status: str = Query("all"),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_reviewer_or_admin(current_user)
    caller_id = current_user.get("id")
    caller_role = normalize_role(current_user)

    active_by_app: Dict[str, Dict[str, Any]] = {}
    for asg in reviewer_assignments_db:
        if asg.get("status") != "active":
            continue
        if caller_role == "reviewer" and asg.get("reviewerId") != caller_id:
            continue
        aid = asg.get("applicationId")
        if aid and aid not in active_by_app:
            active_by_app[aid] = asg

    items: List[Dict[str, Any]] = []
    for app_obj in applications_db:
        aid = app_obj.get("id", "")
        asg = active_by_app.get(aid)
        if caller_role == "reviewer" and not _is_reviewer_assigned_to_app(caller_id, aid):
            continue
        if caller_role != "reviewer" and not asg:
            continue

        owner = users_db.get(app_obj.get("userId", "")) or {}
        summary = _compute_app_review_summary(app_obj)
        rev_status_norm = summary["reviewStatus"].lower().replace(" ", "_")
        req_filter = (status or "all").strip().lower()
        if req_filter != "all" and rev_status_norm != req_filter:
            continue

        items.append({
            "applicationId": aid,
            "productName": app_obj.get("productName"),
            "productCategory": app_obj.get("productCategory"),
            "applicationType": app_obj.get("scheme") or app_obj.get("certificationScheme") or "BIS Certification",
            "manufacturerName": app_obj.get("manufacturer") or owner.get("organisation") or owner.get("fullName") or "Manufacturer",
            "manufacturerEmail": owner.get("email"),
            "submittedAt": app_obj.get("createdAt") or app_obj.get("submittedAt"),
            "assignedAt": asg.get("assignedAt") if asg else None,
            "assignmentId": asg.get("id") if asg else None,
            "applicationStatus": app_obj.get("status"),
            **summary,
        })

    return {"applications": items, "total": len(items)}


@app.get("/api/reviewer/applications/{app_id}")
async def get_reviewer_application_detail(
    app_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_reviewer_or_admin(current_user)
    target_app = require_application_access(app_id, current_user, allow_assigned_reviewer=True, allow_admin=True)
    actual_app_id = target_app["id"]
    owner = users_db.get(target_app.get("userId", "")) or {}
    summary = _compute_app_review_summary(target_app)

    active_assignment = next(
        (a for a in reviewer_assignments_db if a.get("applicationId") == actual_app_id and a.get("status") == "active"),
        None,
    )
    assignment_history = [a for a in reviewer_assignments_db if a.get("applicationId") == actual_app_id]
    docs = [
        {
            **d,
            "version": int(d.get("version") or (d.get("intelligence") or {}).get("validationVersion") or 1),
            "reviewHistory": list(d.get("reviewHistory") or []),
            "fileAvailable": _document_file_exists_on_disk(d),
        }
        for d in documents_db
        if (d.get("applicationId") or "").lower() == actual_app_id.lower()
    ]
    reqs = list(requirements_db.get(actual_app_id, []))

    if normalize_role(current_user) == "reviewer" and active_assignment and summary["reviewStatus"] == "Pending Review":
        start_notif = _emit_user_notification(
            recipient_user_id=target_app.get("userId"),
            event_type="application_review_started",
            title="Application review has started",
            message=f"An assigned BIS reviewer has started reviewing application {actual_app_id}.",
            link_url=f"/applications/{actual_app_id}",
            idempotency_key=f"rev-start-{actual_app_id}-{active_assignment.get('id', 'active')}",
            application_id=actual_app_id,
        )
        if start_notif:
            await broadcaster.broadcast("notification_created", {"userId": target_app.get("userId"), "notification": start_notif})

    return {
        "application": {
            **target_app,
            **summary,
        },
        "manufacturer": {
            "id": owner.get("id"),
            "fullName": owner.get("fullName"),
            "email": owner.get("email"),
            "organisation": owner.get("organisation") or target_app.get("manufacturer"),
            "countryOfOrigin": target_app.get("countryOfOrigin"),
        },
        "assignment": active_assignment,
        "assignmentHistory": assignment_history,
        "requirements": reqs,
        "documents": docs,
    }


@app.post("/api/reviewer/documents/{doc_id}/review")
async def reviewer_submit_document_decision(
    doc_id: str,
    payload: ReviewerDocumentDecisionRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    _require_reviewer_or_admin(current_user)
    target = next((d for d in documents_db if d.get("id") == doc_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Document not found.")
    if target.get("status") == "Replaced":
        raise HTTPException(status_code=409, detail="Replaced documents cannot be reviewed. Review the latest version.")

    app_id = target.get("applicationId")
    if not app_id:
        raise HTTPException(status_code=404, detail="Document application reference is missing.")
    target_app = require_application_access(app_id, current_user, allow_assigned_reviewer=True, allow_admin=True)
    actual_app_id = target_app["id"]

    if target_app.get("userId") == current_user.get("id"):
        raise HTTPException(
            status_code=403,
            detail="Applicants and account owners cannot review or approve their own submitted documents.",
        )

    decision_key = (payload.decision or "").strip().lower()
    decision_to_status = {
        "accept": "Verified",
        "reject": "Rejected",
        "request_correction": "Resubmission Required",
    }
    if decision_key not in decision_to_status:
        raise HTTPException(status_code=422, detail="Decision must be 'accept', 'reject', or 'request_correction'.")

    remarks = (payload.remarks or "").strip()
    if decision_key in {"reject", "request_correction"} and len(remarks) < 5:
        raise HTTPException(
            status_code=422,
            detail="Remarks of at least 5 characters are required when rejecting or requesting corrections.",
        )

    new_status = decision_to_status[decision_key]
    prev_status = target.get("status", "Uploaded")
    now_iso = datetime.now(timezone.utc).isoformat()
    rev_entry = {
        "id": f"rev-{uuid.uuid4().hex[:8]}",
        "decision": decision_key,
        "previousStatus": prev_status,
        "newStatus": new_status,
        "reviewerId": current_user.get("id"),
        "reviewerName": current_user.get("fullName") or current_user.get("email"),
        "remarks": remarks,
        "timestamp": now_iso,
    }

    with state_lock:
        prev_target = dict(target)
        prev_app = dict(target_app)
        prev_acts_len = len(activities_db)

        target["status"] = new_status
        target["verifiedBy"] = current_user.get("id")
        target["verifiedAt"] = now_iso
        if remarks:
            target["verificationNote"] = remarks
        elif decision_key == "accept":
            target["verificationNote"] = "Accepted by assigned BIS reviewer."
        history = list(target.get("reviewHistory") or [])
        history.append(rev_entry)
        target["reviewHistory"] = history

        if decision_key == "accept":
            act_title = f"Document Accepted: {target.get('fileName') or target.get('category')}"
            act_desc = remarks or "Reviewer accepted this document."
        elif decision_key == "reject":
            act_title = f"Document Rejected: {target.get('fileName') or target.get('category')}"
            act_desc = f"Rejection reason: {remarks}"
        else:
            act_title = f"Correction Requested: {target.get('fileName') or target.get('category')}"
            act_desc = f"Correction requested: {remarks}"

        activities_db.insert(0, {
            "id": f"act-{uuid.uuid4().hex[:6]}",
            "applicationId": actual_app_id,
            "title": act_title,
            "description": act_desc,
            "timestamp": now_iso,
            "type": "document_review",
            "actor": current_user.get("fullName") or "Reviewer",
        })

        try:
            recalculate_app(actual_app_id)
            save_state_strict()
        except Exception:
            target.clear()
            target.update(prev_target)
            target_app.clear()
            target_app.update(prev_app)
            del activities_db[: len(activities_db) - prev_acts_len]
            raise critical_persistence_error()

    audit_action = (
        "document_verified" if decision_key == "accept"
        else "document_rejected" if decision_key == "reject"
        else "document_resubmission_requested"
    )
    _record_audit_log(
        actor=current_user,
        action=audit_action,
        target_type="document",
        target_id=doc_id,
        outcome="success",
        request=request,
        details={
            "applicationId": actual_app_id,
            "documentId": doc_id,
            "reviewerId": current_user.get("id"),
            "previousStatus": prev_status,
            "newStatus": new_status,
            "decision": decision_key,
            "remarks": remarks,
            "timestamp": now_iso,
        },
    )

    # Notify manufacturer idempotently via existing notification infrastructure
    owner_uid = target_app.get("userId")
    doc_label = target.get("fileName") or target.get("category") or doc_id
    if decision_key == "accept":
        notif_obj = _emit_user_notification(
            recipient_user_id=owner_uid,
            event_type="document_accepted",
            title="Document accepted",
            message=f"Document '{doc_label}' for application {actual_app_id} has been accepted.",
            link_url=f"/applications/{actual_app_id}",
            idempotency_key=f"doc-rev-{rev_entry['id']}",
            application_id=actual_app_id,
            document_id=doc_id,
        )
    elif decision_key == "reject":
        notif_obj = _emit_user_notification(
            recipient_user_id=owner_uid,
            event_type="document_rejected",
            title="Document rejected",
            message=f"Document '{doc_label}' for application {actual_app_id} was rejected: {remarks}",
            link_url=f"/applications/{actual_app_id}",
            idempotency_key=f"doc-rev-{rev_entry['id']}",
            application_id=actual_app_id,
            document_id=doc_id,
        )
    else:
        notif_obj = _emit_user_notification(
            recipient_user_id=owner_uid,
            event_type="document_correction_requested",
            title="Document correction required",
            message=f"Correction requested for '{doc_label}' on application {actual_app_id}: {remarks}",
            link_url=f"/applications/{actual_app_id}",
            idempotency_key=f"doc-rev-{rev_entry['id']}",
            application_id=actual_app_id,
            document_id=doc_id,
        )
    if notif_obj:
        await broadcaster.broadcast("notification_created", {"userId": owner_uid, "notification": notif_obj})

    post_summary = _compute_app_review_summary(target_app)
    if post_summary["reviewStatus"] == "Review Completed":
        _record_audit_log(
            actor=current_user,
            action="application_review_completed",
            target_type="application",
            target_id=actual_app_id,
            outcome="success",
            request=request,
            details={"applicationId": actual_app_id, "reviewerId": current_user.get("id")},
        )
        active_asg = next(
            (a for a in reviewer_assignments_db if a.get("applicationId") == actual_app_id and a.get("status") == "active"),
            None,
        )
        admin_recipient = (active_asg or {}).get("assignedBy") or next(
            (uid for uid, u in users_db.items() if isinstance(u, dict) and normalize_role(u) in {"super_admin", "admin"}),
            None,
        )
        if admin_recipient:
            adm_notif = _emit_user_notification(
                recipient_user_id=admin_recipient,
                event_type="application_review_completed",
                title="Document review completed",
                message=f"All mandatory documents for application {actual_app_id} have been reviewed and accepted.",
                link_url=f"/reviewer/applications/{actual_app_id}",
                idempotency_key=f"app-rev-done-{actual_app_id}-{rev_entry['id']}",
                application_id=actual_app_id,
            )
            if adm_notif:
                await broadcaster.broadcast("notification_created", {"userId": admin_recipient, "notification": adm_notif})

    await broadcaster.broadcast("document_updated", {"document": target})

    return {
        "document": target,
        "reviewEntry": rev_entry,
        "applicationReviewSummary": post_summary,
    }


@app.get("/api/admin/roles")
def admin_list_roles(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="Administrator privileges required.")
    role_counts = {r: 0 for r in ROLE_PERMISSIONS}
    for u in users_db.values():
        if isinstance(u, dict):
            rk = normalize_role(u)
            role_counts[rk] = role_counts.get(rk, 0) + 1
    return {
        "roles": [
            {
                "role": rk,
                "label": rk.replace("_", " ").title(),
                "permissions": sorted(list(perms)),
                "userCount": role_counts.get(rk, 0),
            }
            for rk, perms in ROLE_PERMISSIONS.items()
        ]
    }


@app.get("/api/admin/permissions")
def admin_list_permissions(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="Administrator privileges required.")
    return {
        "permissions": [
            {"id": k, "description": v} for k, v in PERMISSION_DESCRIPTIONS.items()
        ],
        "matrix": {rk: sorted(list(perms)) for rk, perms in ROLE_PERMISSIONS.items()},
    }


@app.post("/api/admin/roles/assign")
def admin_assign_granular_role(
    user_id: str = Query(...),
    payload: AdminGranularRoleRequest = ...,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    caller_role = normalize_role(current_user)
    if caller_role not in {"admin", "security_admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Insufficient privileges to modify roles.")
    if user_id == current_user.get("id"):
        raise HTTPException(status_code=400, detail="Administrators cannot modify or escalate their own role.")
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required for role changes.")
    reason = (payload.reason or "").strip()
    if len(reason) < 5:
        raise HTTPException(status_code=422, detail="A reason of at least 5 characters is required.")

    req_key = (payload.role or "").strip().lower().replace(" ", "_")
    if req_key == "security_administrator":
        req_key = "security_admin"
    elif req_key == "super_administrator":
        req_key = "super_admin"
    if req_key not in ROLE_PERMISSIONS:
        raise HTTPException(status_code=422, detail="Unsupported role.")

    # Only security_admin or super_admin may grant admin/security_admin/super_admin roles
    if req_key in {"admin", "security_admin", "super_admin"} and not has_permission(current_user, "manage_roles"):
        raise HTTPException(status_code=403, detail="Only Security Administrator or Super Administrator can assign administrative roles.")

    target = users_db.get(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    prev_key = normalize_role(target)
    if prev_key in {"admin", "security_admin", "super_admin"} and not has_permission(current_user, "manage_roles"):
        raise HTTPException(status_code=403, detail="Only Security Administrator or Super Administrator can modify administrative roles.")
    if prev_key == "super_admin" and req_key != "super_admin":
        active_supers = sum(
            1 for u in users_db.values()
            if isinstance(u, dict) and normalize_role(u) == "super_admin" and u.get("accountStatus", "active") == "active"
        )
        if active_supers <= 1:
            raise HTTPException(status_code=409, detail="Cannot demote or remove the last active Super Administrator.")

    label_map = {
        "manufacturer": "Manufacturer",
        "reviewer": "Reviewer",
        "admin": "Admin",
        "security_admin": "Security Administrator",
        "super_admin": "Super Administrator",
    }
    prev_role = target.get("role")
    prev_type = target.get("userType")
    prev_sessions = dict(sessions_db)
    with state_lock:
        target["role"] = req_key
        target["userType"] = label_map[req_key]
        target["roleChangedBy"] = current_user.get("id")
        target["roleChangedAt"] = datetime.now(timezone.utc).isoformat()
        # Revoke active sessions so updated privileges take effect cleanly
        for jti_k in [k for k, v in sessions_db.items() if v == user_id]:
            sessions_db.pop(jti_k, None)
        try:
            _record_audit_log(
                actor=current_user,
                action="admin_role_changed" if req_key in {"admin", "security_admin", "super_admin"} else "role_changed",
                target_type="user",
                target_id=user_id,
                outcome="success",
                request=request,
                details={"previousRole": prev_key, "newRole": req_key, "reason": reason},
            )
            save_state_strict()
        except HTTPException:
            target["role"] = prev_role
            target["userType"] = prev_type
            sessions_db.clear()
            sessions_db.update(prev_sessions)
            raise
        except Exception:
            target["role"] = prev_role
            target["userType"] = prev_type
            sessions_db.clear()
            sessions_db.update(prev_sessions)
            raise critical_persistence_error()

    return {"user": sanitize_user(target), "canonicalRole": req_key}


@app.get("/api/admin/regulatory/sources")
def admin_list_regulatory_sources(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_regulatory_sources")
    reg = getattr(rag_engine, "source_registry", None)
    sources = list((reg.data.get("sources") or {}).values()) if reg else []
    return {"sources": sources, "total": len(sources)}


@app.post("/api/admin/regulatory/sources")
def admin_create_regulatory_source(
    payload: RegulatorySourceCreateRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_regulatory_sources")
    reg = getattr(rag_engine, "source_registry", None)
    if not reg:
        raise HTTPException(status_code=503, detail="Regulatory source registry unavailable.")

    sid = (payload.sourceId or f"SRC-{uuid.uuid4().hex[:8].upper()}").strip()
    sources = reg.data.setdefault("sources", {})
    if sid in sources:
        raise HTTPException(status_code=409, detail="Regulatory source ID already exists.")

    now_iso = datetime.now(timezone.utc).isoformat()
    is_url_valid = bool(payload.officialSourceUrl and str(payload.officialSourceUrl).strip().startswith(("https://www.bis.gov.in/", "https://bis.gov.in/", "https://egazette.gov.in/")))
    is_verified = bool(
        is_url_valid
        and payload.relevanceValidated
        and payload.regulatoryTextValidated
        and bool((payload.standardOrQcoRef or "").strip())
    )
    ver_status = "VERIFIED" if is_verified else "PENDING_VERIFICATION"
    record = {
        "source_id": sid,
        "filename": f"{sid}.manual",
        "document_title": payload.documentTitle.strip(),
        "document_category": payload.documentCategory,
        "official_source_url": payload.officialSourceUrl,
        "issuing_authority": payload.issuingAuthority,
        "standard_or_qco_ref": payload.standardOrQcoRef,
        "publication_date": payload.publicationDate,
        "effective_date": payload.effectiveDate,
        "last_verified_date": payload.lastVerifiedDate or (now_iso if is_verified else None),
        "relevance_validated": bool(payload.relevanceValidated),
        "regulatory_text_validated": bool(payload.regulatoryTextValidated),
        "version": payload.version,
        "active": payload.active,
        "status": "ACTIVE" if payload.active else "INACTIVE",
        "verification_status": ver_status,
        "schemes": payload.schemes or [],
        "updatedBy": current_user.get("id"),
        "changeReason": payload.reason.strip(),
        "lastSyncedAt": now_iso,
        "historicalVersions": [],
    }
    prev_updated_at = reg.data.get("updatedAt")
    sources[sid] = record
    reg.data["updatedAt"] = now_iso
    try:
        _record_audit_log(
            actor=current_user,
            action="regulatory_source_created",
            target_type="regulatory_source",
            target_id=sid,
            outcome="success",
            request=request,
            details={"version": payload.version, "effectiveDate": payload.effectiveDate, "reason": payload.reason},
        )
        reg._save()
    except Exception:
        sources.pop(sid, None)
        reg.data["updatedAt"] = prev_updated_at
        raise critical_persistence_error()
    return record


@app.patch("/api/admin/regulatory/sources/{source_id}")
def admin_update_regulatory_source(
    source_id: str,
    payload: RegulatorySourceUpdateRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_regulatory_sources")
    reg = getattr(rag_engine, "source_registry", None)
    if not reg:
        raise HTTPException(status_code=503, detail="Regulatory source registry unavailable.")
    sources = reg.data.setdefault("sources", {})
    existing = sources.get(source_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Regulatory source not found.")

    prev_record = dict(existing)
    prev_updated_at = reg.data.get("updatedAt")
    now_iso = datetime.now(timezone.utc).isoformat()
    snapshot = {k: v for k, v in existing.items() if k != "historicalVersions"}
    snapshot["supersededAt"] = now_iso
    history = list(existing.get("historicalVersions") or [])
    history.append(snapshot)

    if payload.documentTitle is not None:
        existing["document_title"] = payload.documentTitle.strip()
    if payload.officialSourceUrl is not None:
        existing["official_source_url"] = payload.officialSourceUrl
    if payload.issuingAuthority is not None:
        existing["issuing_authority"] = payload.issuingAuthority
    if payload.standardOrQcoRef is not None:
        existing["standard_or_qco_ref"] = payload.standardOrQcoRef
    if payload.publicationDate is not None:
        existing["publication_date"] = payload.publicationDate
    if payload.effectiveDate is not None:
        existing["effective_date"] = payload.effectiveDate
    if payload.lastVerifiedDate is not None:
        existing["last_verified_date"] = payload.lastVerifiedDate
    if payload.relevanceValidated is not None:
        existing["relevance_validated"] = bool(payload.relevanceValidated)
    if payload.regulatoryTextValidated is not None:
        existing["regulatory_text_validated"] = bool(payload.regulatoryTextValidated)
    if payload.schemes is not None:
        existing["schemes"] = payload.schemes
    if payload.supersededBy is not None:
        existing["superseded_by"] = payload.supersededBy
        existing["status"] = "SUPERSEDED"
    if payload.active is not None:
        existing["active"] = payload.active
        existing["status"] = "ACTIVE" if payload.active else "INACTIVE"
    if payload.version is not None:
        existing["version"] = payload.version
    else:
        existing["version"] = f"{existing.get('version', '1.0')}.1"

    url_val = str(existing.get("official_source_url") or "").strip()
    is_url_valid = url_val.startswith(("https://www.bis.gov.in/", "https://bis.gov.in/", "https://egazette.gov.in/"))
    is_verified = bool(
        is_url_valid
        and existing.get("relevance_validated") is True
        and existing.get("regulatory_text_validated") is True
        and bool(str(existing.get("standard_or_qco_ref") or "").strip())
    )
    existing["verification_status"] = "VERIFIED" if is_verified else "PENDING_VERIFICATION"
    existing["updatedBy"] = current_user.get("id")
    existing["changeReason"] = payload.reason.strip()
    existing["lastSyncedAt"] = now_iso
    existing["historicalVersions"] = history
    reg.data["updatedAt"] = now_iso
    try:
        _record_audit_log(
            actor=current_user,
            action="regulatory_source_updated",
            target_type="regulatory_source",
            target_id=source_id,
            outcome="success",
            request=request,
            details={"version": existing["version"], "status": existing["status"], "reason": payload.reason},
        )
        reg._save()
    except Exception:
        sources[source_id] = prev_record
        reg.data["updatedAt"] = prev_updated_at
        raise critical_persistence_error()
    return existing


@app.get("/api/admin/regulatory/versions")
def admin_list_regulatory_versions(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_regulatory_sources")
    reg = getattr(rag_engine, "source_registry", None)
    sources = (reg.data.get("sources") or {}) if reg else {}
    versions = []
    for sid, rec in sources.items():
        versions.append({
            "sourceId": sid,
            "title": rec.get("document_title"),
            "currentVersion": rec.get("version"),
            "effectiveDate": rec.get("effective_date"),
            "verificationStatus": rec.get("verification_status"),
            "historicalCount": len(rec.get("historicalVersions") or []),
            "historicalVersions": rec.get("historicalVersions") or [],
        })
    return {"versions": versions}


@app.get("/api/admin/regulatory/schemes")
def admin_list_regulatory_schemes(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_regulatory_sources")
    return {"schemes": regulatory_schemes_db}


@app.patch("/api/admin/regulatory/schemes/{scheme_id}")
def admin_update_regulatory_scheme(
    scheme_id: str,
    payload: RegulatorySchemeUpdateRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_regulatory_sources")
    scheme = next((s for s in regulatory_schemes_db if s.get("id") == scheme_id), None)
    if not scheme:
        raise HTTPException(status_code=404, detail="Scheme not found.")
    with state_lock:
        prev_scheme = dict(scheme)
        if payload.active is not None:
            scheme["active"] = payload.active
        if payload.airConditional is not None:
            scheme["airConditional"] = payload.airConditional.strip()
        scheme["version"] = int(scheme.get("version", 1)) + 1
        scheme["updatedBy"] = current_user.get("id")
        scheme["updatedAt"] = datetime.now(timezone.utc).isoformat()
        try:
            _record_audit_log(
                actor=current_user,
                action="regulatory_scheme_updated",
                target_type="regulatory_scheme",
                target_id=scheme_id,
                outcome="success",
                request=request,
                details={"version": scheme["version"], "reason": payload.reason},
            )
            save_state_strict()
        except Exception:
            scheme.clear()
            scheme.update(prev_scheme)
            raise critical_persistence_error()
    return scheme


@app.get("/api/admin/security/alerts")
def admin_list_security_alerts(
    severity: Optional[str] = Query(None),
    alert_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    return {"alerts": central_audit_service.list_alerts(limit=limit, severity=severity, alert_type=alert_type, status=status)}


@app.get("/api/admin/security/alerts/{alert_id}")
def admin_get_security_alert(
    alert_id: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    alert = central_audit_service.get_alert_by_id(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Security alert not found.")
    return alert


def _run_alert_transition(
    *,
    alert_id: str,
    action: str,
    audit_action: str,
    current_user: Dict[str, Any],
    request: Optional[Request],
    note: Optional[str] = None,
    assigned_to: Optional[str] = None,
    expected_version: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    before = central_audit_service.get_alert_by_id(alert_id)
    if not before:
        raise HTTPException(status_code=404, detail="Security alert not found.")
    try:
        updated = central_audit_service.update_alert_incident(
            alert_id,
            action=action,
            actor_id=current_user["id"],
            note=note,
            assigned_to=assigned_to,
            expected_version=expected_version,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="Security alert not found.")
    try:
        _record_audit_log(
            actor=current_user,
            action=audit_action,
            target_type="security_alert",
            target_id=alert_id,
            outcome="success",
            request=request,
            details=details,
        )
    except HTTPException:
        central_audit_service.restore_alert_snapshot(before)
        raise
    except Exception:
        central_audit_service.restore_alert_snapshot(before)
        raise critical_persistence_error()
    return updated


@app.post("/api/admin/security/alerts/{alert_id}/acknowledge")
def admin_acknowledge_alert(
    alert_id: str,
    payload: Optional[AlertNoteRequest] = None,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    return _run_alert_transition(
        alert_id=alert_id,
        action="acknowledge",
        audit_action="security_alert_acknowledged",
        current_user=current_user,
        request=request,
        note=payload.note if payload else None,
        expected_version=payload.expectedVersion if payload else None,
    )


@app.post("/api/admin/security/alerts/{alert_id}/assign")
def admin_assign_alert(
    alert_id: str,
    payload: AlertAssignRequest,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    assignee = users_db.get(payload.assignedTo)
    if not assignee or not _is_admin(assignee):
        raise HTTPException(status_code=400, detail="Alert must be assigned to an active administrator.")
    return _run_alert_transition(
        alert_id=alert_id,
        action="assign",
        audit_action="security_alert_assigned",
        current_user=current_user,
        request=request,
        assigned_to=payload.assignedTo,
        note=payload.note,
        expected_version=payload.expectedVersion,
        details={"assignedTo": payload.assignedTo},
    )


@app.post("/api/admin/security/alerts/{alert_id}/resolve")
def admin_resolve_alert(
    alert_id: str,
    payload: AlertResolveRequest,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    if len((payload.note or "").strip()) < 5:
        raise HTTPException(status_code=422, detail="Resolution explanation (at least 5 characters) is required.")
    return _run_alert_transition(
        alert_id=alert_id,
        action="resolve",
        audit_action="security_alert_resolved",
        current_user=current_user,
        request=request,
        note=payload.note,
        expected_version=payload.expectedVersion,
    )


@app.post("/api/admin/security/alerts/{alert_id}/reopen")
def admin_reopen_alert(
    alert_id: str,
    payload: Optional[AlertNoteRequest] = None,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    return _run_alert_transition(
        alert_id=alert_id,
        action="reopen",
        audit_action="security_alert_reopened",
        current_user=current_user,
        request=request,
        note=payload.note if payload else None,
        expected_version=payload.expectedVersion if payload else None,
    )


@app.post("/api/admin/security/alerts/{alert_id}/note")
def admin_note_alert(
    alert_id: str,
    payload: AlertNoteRequest,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    if not (payload.note or "").strip():
        raise HTTPException(status_code=422, detail="Investigation note cannot be empty.")
    return _run_alert_transition(
        alert_id=alert_id,
        action="note",
        audit_action="security_alert_noted",
        current_user=current_user,
        request=request,
        note=payload.note,
        expected_version=payload.expectedVersion,
    )


@app.post("/api/admin/security/alerts/{alert_id}/notify")
def admin_notify_alert(
    alert_id: str,
    payload: AlertNotifyRequest,
    request: Request = None,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    alert = central_audit_service.get_alert_by_id(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Security alert not found.")
    delivery = deliver_security_alert_notification(
        alert=alert,
        recipient_email=payload.recipientEmail,
        audit_service=central_audit_service,
        send_email_fn=send_transactional_email,
        max_retries=2,
    )
    if delivery.get("status") == "FAILED":
        _record_audit_log(actor=current_user, action="security_notification_failed", target_type="security_alert", target_id=alert_id, outcome="failure", request=request)
    return delivery


@app.get("/api/admin/security/notifications")
def admin_list_security_notifications(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "manage_security_alerts")
    return {"notifications": central_audit_service.list_notifications()}


_cached_ocr_available: Optional[bool] = None
_health_cache_lock = threading.Lock()
_health_audit_cache: Dict[str, Any] = {"ts": 0.0, "ok": False}


def _evaluate_platform_health() -> Dict[str, Any]:
    global _cached_ocr_available
    app_db_ok = isinstance(users_db, dict) and isinstance(applications_db, list)
    now_ts = time.time()
    with _health_cache_lock:
        if (now_ts - float(_health_audit_cache.get("ts", 0.0))) > 30.0:
            try:
                _health_audit_cache["ok"] = bool(central_audit_service.verify_integrity().get("valid", False))
            except Exception:
                _health_audit_cache["ok"] = False
            _health_audit_cache["ts"] = now_ts
        audit_ok = bool(_health_audit_cache["ok"])

        if _cached_ocr_available is None:
            try:
                import pytesseract
                pytesseract.get_tesseract_version()
                _cached_ocr_available = True
            except Exception:
                _cached_ocr_available = False
        ocr_available = bool(_cached_ocr_available)

    storage_ok = os.path.isdir(APPLICANT_UPLOADS_DIR) and os.access(APPLICANT_UPLOADS_DIR, os.W_OK)
    reg = getattr(rag_engine, "source_registry", None)
    reg_count = len((reg.data.get("sources") or {})) if reg and isinstance(getattr(reg, "data", None), dict) else 0
    smtp_cfg = all(bool(os.getenv(k, "").strip()) for k in ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM_EMAIL"))
    wa_cfg = bool(os.getenv("WHATSAPP_ACCESS_TOKEN", "").strip() and os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip())
    pg_health = check_db_health()
    pg_required_ok = (not pg_health["configured"]) or bool(pg_health["connected"])

    if not app_db_ok or not audit_ok or not pg_required_ok:
        readiness = "unhealthy"
    elif not storage_ok or reg_count == 0 or not ocr_available:
        readiness = "degraded"
    else:
        readiness = "ready"

    return {
        "liveness": "alive",
        "readiness": readiness,
        "components": {
            "applicationDb": "connected" if (app_db_ok and pg_required_ok) else "unavailable",
            "postgresDb": "connected" if pg_health["connected"] else ("unavailable" if pg_health["configured"] else "not_configured"),
            "auditDb": "connected" if audit_ok else "unavailable",
            "documentStorage": "operational" if storage_ok else "unavailable",
            "documentProcessing": "operational",
            "ocrEngine": "operational" if ocr_available else "unavailable",
            "regulatoryRegistry": f"operational ({reg_count} sources)" if reg_count > 0 else "unavailable",
            "emailProvider": "configured_unverified" if smtp_cfg else "not_configured",
            "whatsappIntegration": "configured_unverified" if wa_cfg else "not_configured",
        },
        "recentErrors": dict(_api_error_stats),
    }


@app.get("/api/health")
def public_liveness():
    return {"status": "alive"}


@app.get("/api/ready")
def public_readiness(response: Response):
    health = _evaluate_platform_health()
    if health["readiness"] == "unhealthy":
        response.status_code = 503
    return {
        "liveness": health["liveness"],
        "readiness": health["readiness"],
        "components": {
            "applicationDb": health["components"]["applicationDb"],
            "postgresDb": health["components"]["postgresDb"],
            "auditDb": health["components"]["auditDb"],
            "documentStorage": health["components"]["documentStorage"],
        },
    }


@app.post("/api/applications/{app_id}/re-evaluate")
def re_evaluate_application(
    app_id: str,
    payload: ApplicationReEvaluateRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    app_obj = next((a for a in applications_db if a.get("id") == app_id), None)
    if not app_obj:
        raise HTTPException(status_code=404, detail="Application not found.")

    role_key = normalize_role(current_user)
    is_owner = app_obj.get("userId") == current_user.get("id")
    is_assigned_rev = role_key == "reviewer" and any(
        a.get("reviewerId") == current_user.get("id") and a.get("applicationId") == app_id and a.get("status") == "active"
        for a in reviewer_assignments_db
    )
    if not (is_owner or is_assigned_rev or has_permission(current_user, "assign_applications")):
        raise HTTPException(status_code=403, detail="Not authorised to re-evaluate this application.")

    with state_lock:
        prev_snap = app_obj.get("regulatorySnapshot")
        prev_history = list(app_obj.get("evaluationHistory") or [])
        prev_std_code = app_obj.get("standardCode")
        prev_std_title = app_obj.get("standardTitle")

        detected = detect_bis_standard(app_obj.get("productName", ""), app_obj.get("productCategory", ""))
        new_code = detected.get("standard_code") if detected.get("is_supported", True) and detected.get("standard_code") != "No Verified Standard Identified" else (prev_std_code or "Under Determination")
        new_title = detected.get("standard_title") if new_code != "Under Determination" else (prev_std_title or "Standard applicability under verification")
        req_titles = [r.get("title", "") for r in requirements_db.get(app_id, [])]
        new_snap = _build_regulatory_snapshot(
            standard_code=new_code,
            standard_title=new_title,
            certification_scheme=app_obj.get("certificationScheme", "Under Determination"),
            air_status=(app_obj.get("regulatoryProfile") or {}).get("airApplicability", "DETERMINE_BY_SCHEME"),
            checklist_titles=req_titles,
            previous_snapshot_id=prev_snap.get("snapshotId") if isinstance(prev_snap, dict) else None,
            reason=payload.reason.strip(),
        )
        history = list(prev_history)
        if prev_snap and not any(h.get("snapshotId") == prev_snap.get("snapshotId") for h in history if isinstance(h, dict)):
            history.append(prev_snap)
        history.append(new_snap)
        app_obj["regulatorySnapshot"] = new_snap
        app_obj["evaluationHistory"] = history
        app_obj["standardCode"] = new_code
        app_obj["standardTitle"] = new_title
        app_obj["updatedAt"] = datetime.utcnow().isoformat()
        try:
            _record_audit_log(
                actor=current_user,
                action="application_re_evaluated",
                target_type="application",
                target_id=app_id,
                outcome="success",
                request=request,
                details={
                    "previousSnapshotId": prev_snap.get("snapshotId") if isinstance(prev_snap, dict) else None,
                    "newSnapshotId": new_snap["snapshotId"],
                    "reason": payload.reason.strip(),
                },
            )
            save_state_strict()
        except Exception:
            app_obj["regulatorySnapshot"] = prev_snap
            app_obj["evaluationHistory"] = prev_history
            app_obj["standardCode"] = prev_std_code
            app_obj["standardTitle"] = prev_std_title
            raise critical_persistence_error()
    return {"applicationId": app_id, "regulatorySnapshot": new_snap, "evaluationHistory": history}


@app.get("/api/admin/system/health")
def admin_system_health(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "view_platform_health")
    health = _evaluate_platform_health()
    health["performanceMetrics"] = _get_performance_metrics_snapshot()
    health["dbConfig"] = validate_database_config(require_url=False)
    health["ragStatus"] = {"ready": bool(rag_engine is not None)}
    return health


@app.get("/api/admin/system/storage")
def admin_system_storage(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "view_platform_health")
    total_doc_bytes = sum(int(d.get("fileSizeBytes") or 0) for d in documents_db)
    return {
        "usersCount": len(users_db),
        "applicationsCount": len(applications_db),
        "documentsCount": len(documents_db),
        "uploadedDocumentsTotalMb": round(total_doc_bytes / (1024 * 1024), 2),
        "activeSessionsCount": len(sessions_db),
    }


@app.get("/api/admin/system/integrations")
def admin_system_integrations(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_auth_user),
):
    require_permission(current_user, "view_platform_health")
    smtp_cfg = all(bool(os.getenv(k, "").strip()) for k in ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM_EMAIL"))
    wa_cfg = bool(os.getenv("WHATSAPP_ACCESS_TOKEN", "").strip() and os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip())
    gemini_cfg = bool(os.getenv("GEMINI_API_KEY", "").strip() and not os.getenv("GEMINI_API_KEY", "").strip().startswith("your_"))
    ocr_ok = False
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        ocr_ok = True
    except Exception:
        ocr_ok = False
    return {
        "integrations": [
            {"name": "Transactional Email (SMTP)", "status": "configured" if smtp_cfg else "not_configured"},
            {"name": "WhatsApp Business Cloud API", "status": "configured" if wa_cfg else "not_configured"},
            {"name": "Google Gemini AI", "status": "configured" if gemini_cfg else "not_configured"},
            {"name": "Local Tesseract OCR", "status": "operational" if ocr_ok else "unavailable"},
        ]
    }

