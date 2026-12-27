"""
ISense Stage 2.12: Centralised Admin Operations, Granular RBAC & Incident Notification Helpers.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Set

from fastapi import HTTPException

logger = logging.getLogger("isense_admin_ops")

CANONICAL_ROLES: Dict[str, str] = {
    "manufacturer": "Manufacturer",
    "importer": "Manufacturer",
    "brand owner": "Manufacturer",
    "msme": "Manufacturer",
    "other": "Manufacturer",
    "reviewer": "Reviewer",
    "admin": "Admin",
    "security_admin": "Security Administrator",
    "security administrator": "Security Administrator",
    "super_admin": "Super Administrator",
    "super administrator": "Super Administrator",
}

ROLE_PERMISSIONS: Dict[str, Set[str]] = {
    "manufacturer": {
        "own_account",
        "view_own_business_audit",
    },
    "reviewer": {
        "own_account",
        "view_assigned_applications",
        "view_assigned_business_audit",
    },
    "admin": {
        "own_account",
        "view_assigned_applications",
        "manage_manufacturers",
        "manage_reviewers",
        "assign_applications",
        "view_business_audit",
        "manage_regulatory_sources",
        "view_platform_health",
        "view_security_events",
        "manage_security_alerts",
        "manage_basic_roles",
    },
    "security_admin": {
        "own_account",
        "view_business_audit",
        "view_security_events",
        "manage_security_alerts",
        "manage_roles",
        "view_platform_health",
    },
    "super_admin": {
        "own_account",
        "view_assigned_applications",
        "manage_manufacturers",
        "manage_reviewers",
        "assign_applications",
        "view_business_audit",
        "view_security_events",
        "manage_security_alerts",
        "manage_roles",
        "manage_basic_roles",
        "manage_regulatory_sources",
        "view_platform_health",
    },
}

PERMISSION_DESCRIPTIONS: Dict[str, str] = {
    "own_account": "Manage own profile, settings, and account deletion",
    "view_assigned_applications": "View and review assigned BIS applications",
    "manage_manufacturers": "Inspect, suspend, reactivate, and revoke sessions for manufacturers",
    "manage_reviewers": "Inspect reviewer workload and status",
    "assign_applications": "Assign, reassign, and unassign applications to reviewers",
    "view_business_audit": "View business audit trail across platform",
    "view_assigned_business_audit": "View business audit events for assigned applications",
    "view_own_business_audit": "View own business activity audit records",
    "view_security_events": "View security event logs and integrity verification",
    "manage_security_alerts": "Acknowledge, assign, resolve, and reopen security alerts",
    "manage_basic_roles": "Assign Manufacturer or Reviewer roles",
    "manage_roles": "Assign administrative and security roles (excluding self-escalation)",
    "manage_regulatory_sources": "Create, update, and version regulatory sources and schemes",
    "view_platform_health": "View platform readiness, storage metrics, and integration status",
}

DEFAULT_BIS_SCHEMES: List[Dict[str, Any]] = [
    {
        "id": "scheme_i_isi",
        "schemeType": "PRODUCT_CERTIFICATION_SCHEME",
        "officialSchemeName": "BIS Conformity Assessment Scheme I (Standard Mark / ISI Mark)",
        "name": "Scheme I (ISI Mark)",
        "code": "Scheme I",
        "active": True,
        "verificationStatus": "PENDING_VERIFICATION",
        "applicableProductCategories": ["PENDING_VERIFICATION (QCO-notified & voluntary Indian Standards)"],
        "applicableStandards": [],
        "regulatorySourceRefs": [
            "https://www.bis.gov.in/product-certification/product-certification-process/",
            "https://www.bis.gov.in/product-certification/products-under-compulsory-certification/",
        ],
        "retrievedAt": "2026-12-26",
        "effectiveDate": "PENDING_VERIFICATION",
        "manufacturerEligibility": "Domestic manufacturers under Scheme I; foreign manufacturers apply via the separate FMCS pathway where eligible.",
        "domesticApplicable": True,
        "foreignApplicable": "PATHWAY_DEPENDENT",
        "foreignPathway": "FMCS (separate Foreign Manufacturers Certification Scheme pathway for Scheme I products)",
        "airRule": "CONDITIONAL_ON_PATHWAY_AND_PRODUCT",
        "airConditional": "Not required for domestic Scheme I applicants; foreign applicants under FMCS require an Authorised Indian Representative (AIR) subject to product/QCO eligibility.",
        "requiredDocuments": ["Product Technical Data Sheet", "Manufacturer Incorporation & License", "Factory Quality Assurance Plan (QAP)", "Laboratory Test Report"],
        "conditionalRequirements": ["QCO applicability and product-specific IS verification required"],
        "version": 1,
    },
    {
        "id": "fmcs_foreign_isi",
        "schemeType": "FOREIGN_MANUFACTURER_PATHWAY",
        "underlyingScheme": "Scheme I (ISI Mark)",
        "officialSchemeName": "Foreign Manufacturers Certification Scheme (FMCS)",
        "name": "FMCS (Foreign Manufacturer Pathway)",
        "code": "FMCS",
        "active": True,
        "verificationStatus": "PENDING_VERIFICATION",
        "applicableProductCategories": ["PENDING_VERIFICATION (Products covered under BIS Scheme I / FMCS)"],
        "applicableStandards": [],
        "regulatorySourceRefs": [
            "https://www.bis.gov.in/fmcs/certification-process/aboutfmcs/",
            "https://www.bis.gov.in/fmcs/fmcs-faqs/",
            "https://www.bis.gov.in/fmcs/certification-process/nomination-of-air/",
        ],
        "retrievedAt": "2026-12-26",
        "effectiveDate": "PENDING_VERIFICATION",
        "manufacturerEligibility": "Foreign manufacturers located outside India seeking BIS Standard Mark (Scheme I) licence; not an interchangeable standalone scheme.",
        "domesticApplicable": False,
        "foreignApplicable": True,
        "foreignPathway": "FMCS (dedicated foreign pathway for Scheme I)",
        "airRule": "MANDATORY_FOR_FMCS",
        "airConditional": "Authorised Indian Representative (AIR) — Indian resident or Indian corporate entity nominated (e.g., Form VI) — is required for FMCS applications.",
        "requiredDocuments": ["Product Technical Data Sheet", "Manufacturer Incorporation & License", "Authorised Indian Representative (AIR) Nomination"],
        "conditionalRequirements": ["AIR agreement, Indian resident/entity proof, and BIS factory inspection readiness"],
        "version": 1,
    },
    {
        "id": "scheme_ii_crs",
        "schemeType": "PRODUCT_CERTIFICATION_SCHEME",
        "officialSchemeName": "BIS Conformity Assessment Scheme II (Compulsory Registration Scheme — CRS)",
        "name": "Scheme II (Compulsory Registration Scheme - CRS)",
        "code": "Scheme II / CRS",
        "active": True,
        "verificationStatus": "PENDING_VERIFICATION",
        "applicableProductCategories": ["Electronics & IT Equipment (MeitY/MNRE notified QCOs — PENDING_VERIFICATION per product)"],
        "applicableStandards": [],
        "regulatorySourceRefs": [
            "https://www.bis.gov.in/product-certification/products-under-compulsory-certification/",
        ],
        "retrievedAt": "2026-12-26",
        "effectiveDate": "PENDING_VERIFICATION",
        "manufacturerEligibility": "Domestic and foreign manufacturers of notified Electronics, IT, and Solar PV goods (distinct from Scheme I/FMCS).",
        "domesticApplicable": True,
        "foreignApplicable": "QCO_AND_PRODUCT_DEPENDENT",
        "foreignPathway": "CRS Registration with Authorised Indian Representative (AIR) for foreign manufacturers",
        "airRule": "CONDITIONAL_ON_FOREIGN_APPLICANT_AND_QCO",
        "airConditional": "Foreign manufacturers under CRS require an AIR; domestic manufacturers do not require an AIR.",
        "requiredDocuments": ["Product Technical Data Sheet", "Manufacturer Incorporation & License", "BIS-Recognised Lab Test Report"],
        "conditionalRequirements": ["AIR nomination required when manufacturing unit is located outside India"],
        "version": 1,
    },
    {
        "id": "scheme_iv_coc",
        "schemeType": "PRODUCT_CERTIFICATION_SCHEME",
        "officialSchemeName": "BIS Conformity Assessment Scheme IV (Certificate of Conformity — CoC)",
        "name": "Scheme IV (Certificate of Conformity)",
        "code": "Scheme IV",
        "active": True,
        "verificationStatus": "PENDING_VERIFICATION",
        "applicableProductCategories": ["PENDING_VERIFICATION (Specific QCO-notified goods under Schedule II Scheme IV)"],
        "applicableStandards": [],
        "regulatorySourceRefs": [
            "https://www.bis.gov.in/product-certification/products-under-compulsory-certification/",
        ],
        "retrievedAt": "2026-12-26",
        "effectiveDate": "PENDING_VERIFICATION",
        "manufacturerEligibility": "Pending official QCO and product-specific verification; not identical to Scheme II/CRS or Scheme X.",
        "domesticApplicable": "QCO_DEPENDENT",
        "foreignApplicable": "PENDING_VERIFICATION",
        "foreignPathway": "PENDING_VERIFICATION",
        "airRule": "PENDING_VERIFICATION",
        "airConditional": "Foreign eligibility and AIR applicability are PENDING_VERIFICATION against notified QCO.",
        "requiredDocuments": ["Product Technical Data Sheet", "Manufacturer Incorporation & License"],
        "conditionalRequirements": ["PENDING_VERIFICATION against notified QCO"],
        "version": 1,
    },
    {
        "id": "scheme_x_omnibus",
        "schemeType": "PRODUCT_CERTIFICATION_SCHEME",
        "officialSchemeName": "BIS Conformity Assessment Scheme X (Certification / Omnibus Technical Regulation)",
        "name": "Scheme X (Omnibus Technical Regulation)",
        "code": "Scheme X",
        "active": True,
        "verificationStatus": "PENDING_VERIFICATION",
        "applicableProductCategories": ["Machinery & Electrical Equipment (subject to notified Omnibus Technical Regulation QCO — PENDING_VERIFICATION)"],
        "applicableStandards": [],
        "regulatorySourceRefs": [
            "https://www.bis.gov.in/scheme-x-certification/faq-scheme-x-certification/",
        ],
        "retrievedAt": "2026-12-26",
        "effectiveDate": "PENDING_VERIFICATION",
        "manufacturerEligibility": "Manufacturers of machinery and electrical equipment notified under Scheme X QCO; foreign applicability and AIR rules are QCO-dependent.",
        "domesticApplicable": "QCO_DEPENDENT",
        "foreignApplicable": "QCO_AND_PATHWAY_DEPENDENT",
        "foreignPathway": "PENDING_VERIFICATION (Scheme X foreign applicant provisions)",
        "airRule": "CONDITIONAL_ON_NOTIFIED_QCO",
        "airConditional": "Applicability and AIR requirements depend on notified Scheme X QCO effective date and provisions (PENDING_VERIFICATION).",
        "requiredDocuments": ["Product Technical Data Sheet", "Manufacturer Incorporation & License", "Technical File & Risk Assessment"],
        "conditionalRequirements": ["Verify notified QCO effective date and foreign applicant requirements"],
        "version": 1,
    },
]


def normalize_role(user: Optional[Dict[str, Any]]) -> str:
    if not isinstance(user, dict):
        return "manufacturer"
    raw_role = (user.get("role") or user.get("userType") or "manufacturer").strip().lower()
    if raw_role in ROLE_PERMISSIONS:
        return raw_role
    mapped = CANONICAL_ROLES.get(raw_role, "Manufacturer").lower().replace(" ", "_")
    if mapped == "security_administrator":
        return "security_admin"
    if mapped == "super_administrator":
        return "super_admin"
    return mapped if mapped in ROLE_PERMISSIONS else "manufacturer"


def has_permission(user: Optional[Dict[str, Any]], permission: str) -> bool:
    if not isinstance(user, dict):
        return False
    role_key = normalize_role(user)
    return permission in ROLE_PERMISSIONS.get(role_key, set())


def require_permission(user: Optional[Dict[str, Any]], permission: str) -> str:
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    role_key = normalize_role(user)
    if permission not in ROLE_PERMISSIONS.get(role_key, set()):
        raise HTTPException(
            status_code=403,
            detail=f"Permission '{permission}' is required for this operation.",
        )
    return role_key


CRITICAL_PERSISTENCE_ERROR_CODE = "CRITICAL_OPERATION_PERSISTENCE_FAILED"
CRITICAL_PERSISTENCE_ERROR_MESSAGE = (
    "The operation could not be completed because required audit or state persistence "
    "is temporarily unavailable. No changes were applied."
)


def critical_persistence_error() -> HTTPException:
    """Standardised 503 contract for critical audit or state persistence failures."""
    return HTTPException(
        status_code=503,
        detail={
            "code": CRITICAL_PERSISTENCE_ERROR_CODE,
            "message": CRITICAL_PERSISTENCE_ERROR_MESSAGE,
        },
    )


def _is_permanent_smtp_error(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "authentication" in name or "auth" in name or "535" in msg or "invalid recipient" in msg:
        return True
    return False


def deliver_security_alert_notification(
    *,
    alert: Dict[str, Any],
    recipient_email: str,
    audit_service: Any,
    send_email_fn: Callable[[str, str, str, Optional[str]], None],
    max_retries: int = 2,
) -> Dict[str, Any]:
    """
    Deliver a deduplicated, secret-free security alert notification via transactional email.
    Atomically claims a PENDING slot, retries boundedly on transient errors, and distinguishes
    PENDING, ACCEPTED, FAILED, EXHAUSTED, and DEDUPLICATED without exposing credentials.
    """
    clean_recipient = (recipient_email or "").strip().lower()
    if not clean_recipient or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", clean_recipient):
        return audit_service.record_notification_delivery(
            alert_id=alert["id"],
            recipient=clean_recipient or "unconfigured",
            channel="email",
            status="FAILED",
            attempts=0,
            last_error="Invalid or unconfigured recipient email.",
        )

    claimed = audit_service.claim_notification_delivery(
        alert_id=alert["id"],
        recipient=clean_recipient,
        channel="email",
    )
    if claimed is None:
        return {
            "alertId": alert["id"],
            "recipient": clean_recipient,
            "channel": "email",
            "status": "DEDUPLICATED",
            "attempts": 0,
        }

    subject = f"[ISense Security Alert - {alert.get('severity', 'MEDIUM')}] {alert.get('title', 'Security Event')}"
    body = (
        f"ISense Security Operations Alert\n\n"
        f"Alert ID: {alert.get('id')}\n"
        f"Category: {alert.get('alertType')}\n"
        f"Severity: {alert.get('severity')}\n"
        f"Actor Reference: {alert.get('actorId')}\n"
        f"Created At (UTC): {alert.get('createdAt')}\n\n"
        "Please sign in to the ISense Admin Security Operations console to review and investigate."
    )

    last_err: Optional[str] = None
    attempts = 0
    total_allowed = max(1, int(max_retries) + 1)
    for attempt in range(1, total_allowed + 1):
        attempts = attempt
        try:
            send_email_fn(clean_recipient, subject, body, None)
            return audit_service.finalize_notification_delivery(
                claimed["id"],
                status="ACCEPTED",
                attempts=attempts,
                last_error=None,
            )
        except Exception as exc:
            last_err = f"{type(exc).__name__}"
            logger.warning("Security alert notification attempt %d failed (%s)", attempt, last_err)
            if _is_permanent_smtp_error(exc):
                return audit_service.finalize_notification_delivery(
                    claimed["id"],
                    status="FAILED",
                    attempts=attempts,
                    last_error=last_err,
                )

    return audit_service.finalize_notification_delivery(
        claimed["id"],
        status="EXHAUSTED",
        attempts=attempts,
        last_error=last_err or "Retry limit exhausted",
    )


def recover_pending_notifications(
    *,
    audit_service: Any,
    send_email_fn: Callable[[str, str, str, Optional[str]], None],
    max_retries: int = 2,
) -> List[Dict[str, Any]]:
    """
    Recover PENDING security notifications after a backend restart, respecting max_retries.
    """
    total_allowed = max(1, int(max_retries) + 1)
    pending_rows = audit_service.list_pending_notifications(max_attempts=total_allowed)
    results: List[Dict[str, Any]] = []
    for row in pending_rows:
        alert = audit_service.get_alert_by_id(row["alertId"])
        if not alert:
            results.append(
                audit_service.finalize_notification_delivery(
                    row["id"],
                    status="FAILED",
                    attempts=int(row["attempts"]),
                    last_error="AlertNotFound",
                )
            )
            continue

        subject = f"[ISense Security Alert - {alert.get('severity', 'MEDIUM')}] {alert.get('title', 'Security Event')}"
        body = (
            f"ISense Security Operations Alert (Recovered)\n\n"
            f"Alert ID: {alert.get('id')}\n"
            f"Category: {alert.get('alertType')}\n"
            f"Severity: {alert.get('severity')}\n"
            f"Actor Reference: {alert.get('actorId')}\n"
            f"Created At (UTC): {alert.get('createdAt')}\n\n"
            "Please sign in to the ISense Admin Security Operations console to review and investigate."
        )
        attempts = int(row["attempts"])
        last_err = row.get("lastError")
        delivered = False
        permanent_fail = False
        while attempts < total_allowed:
            attempts += 1
            try:
                send_email_fn(row["recipient"], subject, body, None)
                results.append(
                    audit_service.finalize_notification_delivery(
                        row["id"],
                        status="ACCEPTED",
                        attempts=attempts,
                        last_error=None,
                    )
                )
                delivered = True
                break
            except Exception as exc:
                last_err = f"{type(exc).__name__}"
                if _is_permanent_smtp_error(exc):
                    results.append(
                        audit_service.finalize_notification_delivery(
                            row["id"],
                            status="FAILED",
                            attempts=attempts,
                            last_error=last_err,
                        )
                    )
                    permanent_fail = True
                    break
        if not delivered and not permanent_fail:
            results.append(
                audit_service.finalize_notification_delivery(
                    row["id"],
                    status="EXHAUSTED",
                    attempts=attempts,
                    last_error=last_err or "Retry limit exhausted",
                )
            )
    return results
