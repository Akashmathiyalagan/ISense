"""
ISense Multi-Channel Notification Policy & Delivery Orchestrator.

Centralises priority classification, user preference & consent evaluation,
per-channel outbox enqueuing, exponential-backoff retries, and provider dispatch
across Email (Brevo SMTP), WhatsApp (Meta Cloud API templates), Foreground
Desktop (WebSocket + Notification API), and Background Web Push (VAPID).
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from db.database import get_database_url, get_db
from db.repository import PostgresRepository
from email_templates import build_workflow_notification_email
from whatsapp_service import whatsapp_client

logger = logging.getLogger("isense.notifications")

BACKOFF_SCHEDULE_SECONDS = [30, 120, 600]

EVENT_PRIORITY_POLICY: Dict[str, str] = {
    # Critical: security alerts, reviewer action required, document rejection, compliance failure
    "security_alert": "critical",
    "account_locked": "critical",
    "password_changed": "critical",
    "email_changed": "critical",
    "whatsapp_changed": "critical",
    "whatsapp_unlinked": "critical",
    "reviewer_action_required": "critical",
    "document_rejected": "critical",
    "compliance_failure": "critical",
    # Important: assignments, review status, verification, readiness, regulatory updates
    "application_assigned": "important",
    "application_reassigned": "important",
    "application_removed": "important",
    "reviewer_started_review": "important",
    "document_verified": "important",
    "document_corrected": "important",
    "compliance_gap_detected": "important",
    "application_ready": "important",
    "application_status_changed": "important",
    "regulatory_update": "important",
    # Routine: informational or low-urgency confirmations
    "document_uploaded": "routine",
    "application_created": "routine",
    "application_updated": "routine",
    "general_info": "routine",
}

SECURITY_CRITICAL_EVENTS = {
    "security_alert",
    "account_locked",
    "password_changed",
    "email_changed",
    "whatsapp_changed",
    "whatsapp_unlinked",
}

DOCUMENT_EVENTS = {
    "document_uploaded",
    "document_verified",
    "document_rejected",
    "document_corrected",
    "reviewer_action_required",
}

APPLICATION_EVENTS = {
    "application_created",
    "application_updated",
    "application_assigned",
    "application_reassigned",
    "application_removed",
    "reviewer_started_review",
    "application_ready",
    "application_status_changed",
    "compliance_gap_detected",
    "compliance_failure",
}


def classify_event_priority(event_type: str) -> str:
    return EVENT_PRIORITY_POLICY.get((event_type or "").strip().lower(), "important")


def normalize_notification_preferences(raw: Optional[Dict[str, Any]]) -> Dict[str, bool]:
    prefs = dict(raw or {})
    return {
        "inAppNotifications": bool(prefs.get("inAppNotifications", True)),
        "emailNotifications": bool(prefs.get("emailNotifications", True)),
        "whatsappNotifications": bool(prefs.get("whatsappNotifications", False)),
        "whatsappOptIn": bool(prefs.get("whatsappOptIn", False)),
        "desktopNotifications": bool(prefs.get("desktopNotifications", True)),
        "criticalNotifications": bool(prefs.get("criticalNotifications", True)),
        "importantNotifications": bool(prefs.get("importantNotifications", True)),
        "routineNotifications": bool(prefs.get("routineNotifications", True)),
        "applicationStatusUpdates": bool(prefs.get("applicationStatusUpdates", True)),
        "documentValidationUpdates": bool(prefs.get("documentValidationUpdates", True)),
        "regulatoryNotifications": bool(prefs.get("regulatoryNotifications", True)),
        "securityAlerts": True,
    }


def _is_smtp_configured() -> bool:
    return all(
        bool(os.getenv(k, "").strip())
        for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM_EMAIL")
    )


def _is_whatsapp_template_configured() -> bool:
    return whatsapp_client.is_configured() and bool(os.getenv("WHATSAPP_NOTIFY_TEMPLATE_NAME", "").strip())


def _is_web_push_configured() -> bool:
    has_keys = all(
        bool(os.getenv(k, "").strip())
        for k in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT")
    )
    has_lib = importlib.util.find_spec("pywebpush") is not None
    return has_keys and has_lib


def get_channel_capabilities() -> Dict[str, Any]:
    return {
        "inAppSupported": True,
        "desktopForegroundSupported": True,
        "emailConfigured": _is_smtp_configured(),
        "whatsappConfigured": whatsapp_client.is_configured(),
        "whatsappTemplateConfigured": _is_whatsapp_template_configured(),
        "webPushConfigured": _is_web_push_configured(),
        "vapidPublicKey": os.getenv("VAPID_PUBLIC_KEY", "").strip() if _is_web_push_configured() else None,
    }


def _priority_and_category_allowed(prefs: Dict[str, bool], event_type: str, priority: str) -> bool:
    if event_type in SECURITY_CRITICAL_EVENTS:
        return True
    if priority == "critical" and not prefs["criticalNotifications"]:
        return False
    if priority == "important" and not prefs["importantNotifications"]:
        return False
    if priority == "routine" and not prefs["routineNotifications"]:
        return False
    if event_type in DOCUMENT_EVENTS and not prefs["documentValidationUpdates"]:
        return False
    if event_type in APPLICATION_EVENTS and not prefs["applicationStatusUpdates"]:
        return False
    if event_type == "regulatory_update" and not prefs["regulatoryNotifications"]:
        return False
    return True


def evaluate_channel_eligibility(
    *,
    user: Dict[str, Any],
    wa_link: Optional[Dict[str, Any]],
    event_type: str,
    priority: str,
    has_active_push_subs: bool = False,
) -> Dict[str, Any]:
    prefs = normalize_notification_preferences(user.get("notificationPreferences"))
    allowed_by_tier = _priority_and_category_allowed(prefs, event_type, priority)

    in_app_enabled = True if event_type in SECURITY_CRITICAL_EVENTS else prefs["inAppNotifications"]
    desktop_fg_enabled = bool(prefs["desktopNotifications"] and allowed_by_tier and priority in ("critical", "important"))

    email_addr = (user.get("email") or "").strip()
    email_enabled = bool(
        email_addr
        and allowed_by_tier
        and (prefs["emailNotifications"] or event_type in SECURITY_CRITICAL_EVENTS)
        and priority in ("critical", "important")
    )

    wa_verified = bool(wa_link and wa_link.get("verified") and wa_link.get("e164"))
    whatsapp_enabled = bool(
        prefs["whatsappNotifications"]
        and prefs["whatsappOptIn"]
        and wa_verified
        and allowed_by_tier
        and priority in ("critical", "important")
    )

    web_push_enabled = bool(
        has_active_push_subs
        and prefs["desktopNotifications"]
        and allowed_by_tier
        and priority in ("critical", "important")
    )

    return {
        "priority": priority,
        "in_app": in_app_enabled,
        "desktop_foreground": desktop_fg_enabled,
        "email": email_enabled,
        "whatsapp": whatsapp_enabled,
        "whatsapp_e164": wa_link.get("e164") if wa_verified and wa_link else None,
        "web_push": web_push_enabled,
        "email_address": email_addr or None,
    }


def enqueue_multichannel_deliveries_tx(
    session,
    *,
    user: Dict[str, Any],
    wa_link: Optional[Dict[str, Any]],
    notification_id: Optional[str],
    event_id: str,
    event_type: str,
    title: str,
    message: str,
    link_url: str,
    application_id: Optional[str] = None,
    base_url: str = "http://localhost:8080",
) -> List[Dict[str, Any]]:
    """
    Evaluate policy + consent and enqueue per-channel delivery rows inside an existing DB transaction.
    """
    priority = classify_event_priority(event_type)
    uid = str(user.get("id") or "")
    push_subs = PostgresRepository.list_active_push_subscriptions_tx(session, user_id=uid)
    decision = evaluate_channel_eligibility(
        user=user,
        wa_link=wa_link,
        event_type=event_type,
        priority=priority,
        has_active_push_subs=len(push_subs) > 0,
    )

    enqueued: List[Dict[str, Any]] = []
    clean_base = (base_url or "http://localhost:8080").rstrip("/")
    full_action_url = f"{clean_base}{link_url}" if link_url.startswith("/") else link_url

    common_payload = {
        "title": title[:160],
        "message": message[:600],
        "linkUrl": link_url[:512],
        "actionUrl": full_action_url[:512],
        "applicationId": application_id,
        "recipientName": (user.get("fullName") or "").strip()[:120] or None,
    }

    if decision["email"]:
        smtp_ok = _is_smtp_configured()
        row, _ = PostgresRepository.enqueue_delivery_tx(
            session,
            notification_id=notification_id,
            recipient_user_id=uid,
            event_id=event_id,
            event_type=event_type,
            priority=priority,
            channel="email",
            idempotency_key=f"{event_id}:email",
            payload_json={**common_payload, "recipientEmail": decision["email_address"]},
            status="PENDING" if smtp_ok else "FAILED",
            provider_response_category=None if smtp_ok else "SMTP_NOT_CONFIGURED",
            failure_category=None if smtp_ok else "NOT_CONFIGURED",
            error_summary=None if smtp_ok else "SMTP transport is not configured.",
        )
        enqueued.append(row)

    if decision["whatsapp"]:
        wa_ok = _is_whatsapp_template_configured()
        row, _ = PostgresRepository.enqueue_delivery_tx(
            session,
            notification_id=notification_id,
            recipient_user_id=uid,
            event_id=event_id,
            event_type=event_type,
            priority=priority,
            channel="whatsapp",
            idempotency_key=f"{event_id}:whatsapp",
            payload_json={**common_payload, "recipientWa": decision["whatsapp_e164"]},
            status="PENDING" if wa_ok else "FAILED",
            provider_response_category=None if wa_ok else "TEMPLATE_NOT_CONFIGURED",
            failure_category=None if wa_ok else "NOT_CONFIGURED",
            error_summary=None if wa_ok else "WhatsApp notification template is not configured.",
        )
        enqueued.append(row)

    if decision["web_push"]:
        vapid_ok = _is_web_push_configured()
        row, _ = PostgresRepository.enqueue_delivery_tx(
            session,
            notification_id=notification_id,
            recipient_user_id=uid,
            event_id=event_id,
            event_type=event_type,
            priority=priority,
            channel="web_push",
            idempotency_key=f"{event_id}:web_push",
            payload_json=common_payload,
            status="PENDING" if vapid_ok else "FAILED",
            provider_response_category=None if vapid_ok else "VAPID_NOT_CONFIGURED",
            failure_category=None if vapid_ok else "NOT_CONFIGURED",
            error_summary=None if vapid_ok else "Web Push VAPID keys or pywebpush library are not configured.",
        )
        enqueued.append(row)

    return enqueued


async def _dispatch_single_delivery(
    delivery: Dict[str, Any],
    *,
    email_sender: Callable[..., None],
) -> Dict[str, Any]:
    channel = delivery["channel"]
    payload = delivery.get("payload") or {}
    attempt = int(delivery.get("attemptCount") or 1)
    max_attempts = int(delivery.get("maxAttempts") or 3)

    def _retry_or_fail(
        *,
        permanent: bool,
        response_category: str,
        failure_category: str,
        error_summary: str,
    ) -> Dict[str, Any]:
        if permanent:
            return {
                "status": "PERMANENT_FAILURE",
                "provider_response_category": response_category,
                "failure_category": failure_category,
                "error_summary": error_summary[:255],
                "next_retry_at": None,
            }
        if attempt >= max_attempts:
            return {
                "status": "FAILED",
                "provider_response_category": response_category,
                "failure_category": failure_category,
                "error_summary": error_summary[:255],
                "next_retry_at": None,
            }
        delay = BACKOFF_SCHEDULE_SECONDS[min(attempt - 1, len(BACKOFF_SCHEDULE_SECONDS) - 1)]
        return {
            "status": "RETRY_SCHEDULED",
            "provider_response_category": response_category,
            "failure_category": failure_category,
            "error_summary": error_summary[:255],
            "next_retry_at": datetime.now(timezone.utc) + timedelta(seconds=delay),
        }

    if channel == "email":
        recipient = payload.get("recipientEmail")
        if not recipient:
            return _retry_or_fail(
                permanent=True,
                response_category="MISSING_EMAIL",
                failure_category="INVALID_RECIPIENT",
                error_summary="Recipient email address missing.",
            )
        if not _is_smtp_configured():
            return _retry_or_fail(
                permanent=True,
                response_category="SMTP_NOT_CONFIGURED",
                failure_category="NOT_CONFIGURED",
                error_summary="SMTP configuration incomplete.",
            )
        subject, plain_body, html_body = build_workflow_notification_email(
            title=payload.get("title", "ISense Notification"),
            message=payload.get("message", ""),
            action_url=payload.get("actionUrl"),
            priority=delivery.get("priority", "important"),
            application_id=payload.get("applicationId"),
            recipient_name=payload.get("recipientName"),
        )
        try:
            await asyncio.to_thread(email_sender, recipient, subject, plain_body, html_body)
            return {
                "status": "SENT_TO_PROVIDER",
                "provider_response_category": "SMTP_ACCEPTED",
                "next_retry_at": None,
            }
        except Exception as exc:
            err_msg = str(exc)[:200] or type(exc).__name__
            return _retry_or_fail(
                permanent=False,
                response_category="SMTP_ERROR",
                failure_category="TRANSIENT_SMTP_ERROR",
                error_summary=f"SMTP delivery failed: {err_msg}",
            )

    if channel == "whatsapp":
        recipient_wa = payload.get("recipientWa")
        if not recipient_wa:
            return _retry_or_fail(
                permanent=True,
                response_category="MISSING_WHATSAPP",
                failure_category="INVALID_RECIPIENT",
                error_summary="Verified WhatsApp link missing.",
            )
        params = [
            payload.get("title", "ISense Update"),
            payload.get("message", ""),
            payload.get("applicationId") or "ISense Portal",
        ]
        res = await whatsapp_client.send_template_message(
            recipient_wa_id=recipient_wa,
            body_params=params,
        )
        if res.get("success"):
            return {
                "status": "SENT_TO_PROVIDER",
                "provider_ref": res.get("message_id"),
                "provider_response_category": res.get("response_category", "META_ACCEPTED"),
                "next_retry_at": None,
            }
        return _retry_or_fail(
            permanent=bool(res.get("permanent") or res.get("not_configured")),
            response_category=str(res.get("response_category") or "META_ERROR"),
            failure_category=str(res.get("failure_category") or "PROVIDER_ERROR"),
            error_summary=str(res.get("error") or "WhatsApp template delivery failed."),
        )

    if channel == "web_push":
        if not _is_web_push_configured():
            return _retry_or_fail(
                permanent=True,
                response_category="VAPID_NOT_CONFIGURED",
                failure_category="NOT_CONFIGURED",
                error_summary="Web Push VAPID keys or pywebpush library are not configured.",
            )
        import json
        from pywebpush import webpush, WebPushException  # type: ignore

        vapid_private = os.getenv("VAPID_PRIVATE_KEY", "").strip()
        vapid_subject = os.getenv("VAPID_SUBJECT", "mailto:support@isense.local").strip()
        with get_db() as pg_session:
            subs = PostgresRepository.list_active_push_subscriptions_tx(
                pg_session, user_id=delivery["recipientUserId"]
            )
        if not subs:
            return _retry_or_fail(
                permanent=True,
                response_category="NO_ACTIVE_SUBSCRIPTIONS",
                failure_category="INVALID_RECIPIENT",
                error_summary="No active Web Push subscriptions for user.",
            )
        push_payload = json.dumps({
            "notificationId": delivery.get("notificationId"),
            "title": payload.get("title", "ISense Notification"),
            "body": payload.get("message", ""),
            "linkUrl": payload.get("linkUrl", "/dashboard"),
            "priority": delivery.get("priority", "important"),
        })
        any_sent = False
        last_err = "Web Push delivery failed."
        for sub in subs:
            sub_info = {
                "endpoint": sub["endpoint"],
                "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
            }
            try:
                await asyncio.to_thread(
                    webpush,
                    subscription_info=sub_info,
                    data=push_payload,
                    vapid_private_key=vapid_private,
                    vapid_claims={"sub": vapid_subject},
                )
                any_sent = True
            except WebPushException as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in (404, 410):
                    with get_db() as pg_session:
                        PostgresRepository.deactivate_push_subscription_tx(
                            pg_session, user_id=delivery["recipientUserId"], endpoint=sub["endpoint"]
                        )
                last_err = f"WebPush HTTP {status_code or 'error'}"
            except Exception as exc:
                last_err = f"WebPush error: {type(exc).__name__}"
        if any_sent:
            return {
                "status": "SENT_TO_PROVIDER",
                "provider_response_category": "PUSH_ACCEPTED",
                "next_retry_at": None,
            }
        return _retry_or_fail(
            permanent=False,
            response_category="PUSH_ERROR",
            failure_category="TRANSIENT_PUSH_ERROR",
            error_summary=last_err,
        )

    return _retry_or_fail(
        permanent=True,
        response_category="UNSUPPORTED_CHANNEL",
        failure_category="INVALID_CHANNEL",
        error_summary=f"Unsupported delivery channel: {channel}",
    )


async def process_pending_deliveries(
    *,
    email_sender: Callable[..., None],
    batch_size: int = 20,
) -> Dict[str, int]:
    """Claim and dispatch due outbox deliveries in PostgreSQL."""
    stats = {"claimed": 0, "sent": 0, "retried": 0, "failed": 0}
    if not get_database_url():
        return stats
    with get_db() as pg_session:
        claimed = PostgresRepository.claim_due_deliveries_tx(pg_session, limit=batch_size)
    stats["claimed"] = len(claimed)
    for item in claimed:
        outcome = await _dispatch_single_delivery(item, email_sender=email_sender)
        with get_db() as pg_session:
            PostgresRepository.mark_delivery_result_tx(
                pg_session,
                delivery_id=item["id"],
                status=outcome["status"],
                provider_ref=outcome.get("provider_ref"),
                provider_response_category=outcome.get("provider_response_category"),
                failure_category=outcome.get("failure_category"),
                error_summary=outcome.get("error_summary"),
                next_retry_at=outcome.get("next_retry_at"),
            )
        if outcome["status"] == "SENT_TO_PROVIDER":
            stats["sent"] += 1
        elif outcome["status"] == "RETRY_SCHEDULED":
            stats["retried"] += 1
        else:
            stats["failed"] += 1
    return stats


def schedule_delivery_drain(email_sender: Callable[..., None]) -> None:
    """Trigger non-blocking async delivery drain on the active event loop if available."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(process_pending_deliveries(email_sender=email_sender))
    except RuntimeError:
        # No active event loop (e.g. synchronous test thread); startup/worker drain handles it
        pass
