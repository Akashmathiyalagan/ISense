"""
ISense Stage 2.13: Idempotent Data Migration Tool (JSON + SQLite -> PostgreSQL).

Reads legacy stores read-only, creates a pre-migration backup, imports records
idempotently using stable primary keys, preserves audit hash chains, and
produces a verified migration summary. Never deletes or overwrites source files.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from admin_operations import DEFAULT_BIS_SCHEMES, normalize_role
from db.database import Base, get_db, get_engine, init_db_engine
from db.models import (
    AccountTombstone,
    Application,
    ApplicationActivity,
    ApplicationDocument,
    ApplicationRequirement,
    AuditActorLabel,
    AuditEvent,
    BusinessAuditEvent,
    LegalHold,
    ManufacturerProfile,
    MigrationQuarantine,
    Organisation,
    OrganisationMembership,
    OtpChallenge,
    PendingRegistration,
    RagConversation,
    RagMessage,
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
    SupportTicket,
    User,
    UserSession,
    WhatsappLink,
    WhatsappQuestionnaireSession,
)
from db.repository import PostgresRepository


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_or_fallback(val: Any, fallback: Optional[str] = None) -> str:
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(float(val), tz=timezone.utc).isoformat()
    if isinstance(val, str) and val.strip():
        s = val.strip()
        try:
            datetime.fromisoformat(s.replace("Z", "+00:00"))
            return s
        except ValueError:
            try:
                return datetime.fromtimestamp(float(s), tz=timezone.utc).isoformat()
            except ValueError:
                pass
    return fallback or _now_iso()


def _backup_legacy_files(storage_dir: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = os.path.join(storage_dir, f"pre_pg_migration_backup_{ts}")
    os.makedirs(backup_dir, exist_ok=True)
    for fname in (
        "isense_db.json",
        "audit_trail.sqlite3",
        "audit.sqlite3",
        "registration.sqlite3",
        "whatsapp_links.sqlite3",
        "regulatory_sources_registry.json",
    ):
        src = os.path.join(storage_dir, fname)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(backup_dir, fname))
    return backup_dir


def _quarantine_record(
    session: Session,
    *,
    source_store: str,
    source_table: str,
    source_record_id: str,
    reason_code: str,
    payload: Any,
    summary: Dict[str, Any],
) -> None:
    existing = session.execute(
        select(MigrationQuarantine).where(
            MigrationQuarantine.source_store == source_store,
            MigrationQuarantine.source_table == source_table,
            MigrationQuarantine.source_record_id == str(source_record_id),
            MigrationQuarantine.reason_code == reason_code,
        )
    ).scalar_one_or_none()
    if not existing:
        session.add(
            MigrationQuarantine(
                source_store=source_store,
                source_table=source_table,
                source_record_id=str(source_record_id),
                reason_code=reason_code,
                original_payload_json=payload if isinstance(payload, dict) else {"raw": str(payload)},
                status="OPEN",
            )
        )
        session.flush()
    q_counts = summary.setdefault("quarantinedCounts", {})
    q_counts[source_table] = q_counts.get(source_table, 0) + 1


def _sync_serial_sequences(session: Session) -> Dict[str, Optional[int]]:
    """Run setval() on all serial/identity columns when running on PostgreSQL."""
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return {}
    targets = [
        ("audit_events", "seq"),
        ("business_audit_events", "seq"),
        ("security_events", "seq"),
        ("security_alert_history", "id"),
        ("regulatory_source_versions", "id"),
        ("regulatory_evaluation_history", "id"),
        ("rate_limit_events", "id"),
        ("legal_hold_history", "id"),
        ("migration_quarantine", "id"),
    ]
    synced: Dict[str, Optional[int]] = {}
    for table_name, col_name in targets:
        try:
            max_val = session.execute(text(f"SELECT MAX({col_name}) FROM {table_name}")).scalar_one()
            if max_val is not None:
                session.execute(
                    text(
                        "SELECT setval(pg_get_serial_sequence(:tbl, :col), :val, true)"
                    ),
                    {"tbl": table_name, "col": col_name, "val": int(max_val)},
                )
            else:
                session.execute(
                    text(
                        "SELECT setval(pg_get_serial_sequence(:tbl, :col), 1, false)"
                    ),
                    {"tbl": table_name, "col": col_name},
                )
            synced[f"{table_name}.{col_name}"] = int(max_val) if max_val is not None else 0
        except Exception:
            synced[f"{table_name}.{col_name}"] = None
    return synced


def _verify_uploads_manifest(session: Session, storage_dir: str) -> Dict[str, Any]:
    """Verify SHA-256 checksums for ApplicationDocument files present on disk and repair missing checksums from physical files."""
    uploads_root = os.path.join(os.path.abspath(storage_dir), "applicant_uploads")
    disk_files_by_rel: Dict[str, str] = {}
    disk_files_by_doc_prefix: Dict[tuple[str, str], str] = {}
    if os.path.isdir(uploads_root):
        for root, _, files in os.walk(uploads_root):
            for fn in files:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, uploads_root).replace("\\", "/")
                disk_files_by_rel[rel] = full
                parts = rel.split("/", 1)
                if len(parts) == 2 and "_" in parts[1]:
                    doc_prefix = parts[1].split("_", 1)[0]
                    disk_files_by_doc_prefix[(parts[0], doc_prefix)] = full

    docs = session.execute(select(ApplicationDocument)).scalars().all()
    checked = 0
    matched = 0
    repaired = 0
    mismatched: List[str] = []
    missing_on_disk = 0
    no_checksum = 0
    matched_paths: set[str] = set()
    manifest_items: List[Dict[str, Any]] = []

    for doc in docs:
        extra = dict(doc.extra_json or {})
        candidate_paths: List[str] = []
        if doc.storage_path:
            candidate_paths.append(doc.storage_path)
            if not os.path.isabs(doc.storage_path):
                candidate_paths.append(os.path.join(uploads_root, doc.storage_path))
                candidate_paths.append(os.path.join(storage_dir, doc.storage_path))
        if isinstance(extra.get("filePath"), str) and extra.get("filePath"):
            fp = extra["filePath"]
            candidate_paths.append(fp)
            if not os.path.isabs(fp):
                candidate_paths.append(os.path.join(os.path.abspath(storage_dir), fp.lstrip("/\\")))
        if (doc.application_id, doc.id) in disk_files_by_doc_prefix:
            candidate_paths.append(disk_files_by_doc_prefix[(doc.application_id, doc.id)])

        file_path = next((p for p in candidate_paths if p and os.path.isfile(p)), None)
        if not file_path:
            missing_on_disk += 1
            if not doc.sha256:
                no_checksum += 1
            extra["storageIntegrity"] = "MISSING_ON_DISK"
            doc.extra_json = extra
            manifest_items.append(
                {
                    "documentId": doc.id,
                    "applicationId": doc.application_id,
                    "fileName": doc.file_name,
                    "status": "MISSING_ON_DISK",
                    "sha256Present": bool(doc.sha256),
                }
            )
            continue

        matched_paths.add(os.path.abspath(file_path))
        if not doc.storage_path:
            doc.storage_path = file_path
        checked += 1
        h = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        actual_sha = h.hexdigest().lower()

        if not doc.sha256:
            doc.sha256 = actual_sha
            extra["storageIntegrity"] = "VERIFIED"
            extra["sha256RepairedFromDisk"] = True
            doc.extra_json = extra
            repaired += 1
            matched += 1
            status = "REPAIRED_AND_VERIFIED"
        elif actual_sha == doc.sha256.strip().lower():
            extra["storageIntegrity"] = "VERIFIED"
            doc.extra_json = extra
            matched += 1
            status = "VERIFIED"
        else:
            # Never overwrite an existing mismatched checksum
            extra["storageIntegrity"] = "CHECKSUM_MISMATCH"
            extra["actualSha256OnDisk"] = actual_sha
            doc.extra_json = extra
            mismatched.append(doc.id)
            status = "CHECKSUM_MISMATCH"

        manifest_items.append(
            {
                "documentId": doc.id,
                "applicationId": doc.application_id,
                "fileName": doc.file_name,
                "status": status,
                "sha256": doc.sha256,
                "storagePath": doc.storage_path,
            }
        )

    unreferenced_files = sum(1 for p in disk_files_by_rel.values() if os.path.abspath(p) not in matched_paths)
    return {
        "uploadsRoot": uploads_root,
        "totalDocuments": len(docs),
        "checkedOnDisk": checked,
        "matched": matched,
        "repairedChecksums": repaired,
        "mismatched": mismatched,
        "missingOnDisk": missing_on_disk,
        "noChecksum": no_checksum,
        "physicalFilesOnDisk": len(disk_files_by_rel),
        "unreferencedFilesOnDisk": unreferenced_files,
        "valid": len(mismatched) == 0,
        "manifest": manifest_items,
    }


def run_migration(
    *,
    storage_dir: str,
    database_url: str | None = None,
    create_backup: bool = True,
) -> Dict[str, Any]:
    init_db_engine(database_url)
    eng = get_engine()
    if eng is None:
        raise RuntimeError("DATABASE_URL is required for PostgreSQL migration.")
    Base.metadata.create_all(bind=eng, checkfirst=True)

    backup_path = _backup_legacy_files(storage_dir) if create_backup else None
    summary: Dict[str, Any] = {
        "backupPath": backup_path,
        "sourceCounts": {},
        "importedCounts": {},
        "skippedCounts": {},
        "quarantinedCounts": {},
        "invalidCounts": {},
        "integrityChecks": {},
    }

    json_path = os.path.join(storage_dir, "isense_db.json")
    db_data: Dict[str, Any] = {}
    if os.path.isfile(json_path):
        with open(json_path, "r", encoding="utf-8") as f:
            db_data = json.load(f)

    with get_db() as session:
        # 1. Users, Deterministic Organisations ("org-" + user_id), Memberships & Profiles
        users_raw = db_data.get("users") or {}
        summary["sourceCounts"]["users"] = len(users_raw)
        imp_users = skip_users = 0
        imp_orgs = skip_orgs = 0
        for uid, u in users_raw.items():
            if not isinstance(u, dict) or not u.get("email"):
                summary["invalidCounts"]["users"] = summary["invalidCounts"].get("users", 0) + 1
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="users",
                    source_record_id=str(uid),
                    reason_code="MALFORMED_RECORD",
                    payload=u,
                    summary=summary,
                )
                continue

            org_id = f"org-{uid}"
            if not session.get(Organisation, org_id):
                org_name = (u.get("organisation") or u.get("fullName") or f"Organisation {uid}").strip()[:255]
                session.add(
                    Organisation(
                        id=org_id,
                        name=org_name,
                        country=u.get("applicantCountry") or "India",
                        status="active",
                    )
                )
                imp_orgs += 1
            else:
                skip_orgs += 1

            if session.get(User, uid):
                skip_users += 1
            else:
                norm_r = normalize_role(u)
                session.add(
                    User(
                        id=uid,
                        full_name=u.get("fullName") or "User",
                        email=str(u.get("email")).strip().lower(),
                        password_hash=u.get("passwordHash") or "",
                        phone=u.get("phone"),
                        user_type=u.get("userType") or "Manufacturer",
                        role=norm_r,
                        organisation=u.get("organisation"),
                        email_verified=bool(u.get("emailVerified", True)),
                        whatsapp_verified=bool(u.get("whatsappVerified", False)),
                        account_status=u.get("accountStatus", "active"),
                        preferences_json=u.get("preferences") or {},
                    )
                )
                imp_users += 1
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
            if not session.get(ManufacturerProfile, prof_id):
                com_mfg = u.get("countryOfManufacture") or "India"
                session.add(
                    ManufacturerProfile(
                        id=prof_id,
                        organisation_id=org_id,
                        user_id=uid,
                        legal_entity=u.get("organisation"),
                        applicant_country=u.get("applicantCountry") or "India",
                        country_of_manufacture=com_mfg,
                        is_foreign_manufacturer=(str(com_mfg).strip().lower() != "india"),
                        factory_location=u.get("factoryLocation"),
                        company_review_required=bool(u.get("companyReviewRequired", False)),
                    )
                )
        summary["importedCounts"]["users"] = imp_users
        summary["skippedCounts"]["users"] = skip_users
        summary["importedCounts"]["organisations"] = imp_orgs
        summary["skippedCounts"]["organisations"] = skip_orgs
        session.flush()

        # 2. Sessions
        sess_raw = db_data.get("sessions") or {}
        summary["sourceCounts"]["sessions"] = len(sess_raw)
        imp_sess = skip_sess = 0
        for jti, uid in sess_raw.items():
            if not session.get(User, uid):
                continue
            if session.get(UserSession, jti):
                skip_sess += 1
                continue
            session.add(UserSession(jti=jti, user_id=uid, revoked=False))
            imp_sess += 1
        summary["importedCounts"]["sessions"] = imp_sess
        summary["skippedCounts"]["sessions"] = skip_sess

        # 3. Regulatory Schemes
        schemes_raw = db_data.get("regulatorySchemes") or DEFAULT_BIS_SCHEMES
        summary["sourceCounts"]["regulatorySchemes"] = len(schemes_raw)
        imp_sch = skip_sch = 0
        for sc in schemes_raw:
            sid = sc.get("id")
            if not sid:
                continue
            if session.get(RegulatoryScheme, sid):
                skip_sch += 1
                continue
            session.add(
                RegulatoryScheme(
                    id=sid,
                    scheme_type=sc.get("schemeType", "PRODUCT_CERTIFICATION_SCHEME"),
                    official_scheme_name=sc.get("officialSchemeName") or sc.get("name", sid),
                    name=sc.get("name", sid),
                    code=sc.get("code", sid),
                    active=bool(sc.get("active", True)),
                    verification_status=sc.get("verificationStatus", "PENDING_VERIFICATION"),
                    air_conditional=sc.get("airConditional"),
                    metadata_json=sc,
                    version=int(sc.get("version", 1)),
                )
            )
            imp_sch += 1
        summary["importedCounts"]["regulatorySchemes"] = imp_sch
        summary["skippedCounts"]["regulatorySchemes"] = skip_sch

        # 4. Applications, Requirements, Documents & Snapshots
        apps_raw = db_data.get("applications") or []
        summary["sourceCounts"]["applications"] = len(apps_raw)
        imp_apps = skip_apps = 0
        for a in apps_raw:
            if not isinstance(a, dict) or not a.get("id"):
                summary["invalidCounts"]["applications"] = summary["invalidCounts"].get("applications", 0) + 1
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="applications",
                    source_record_id=str(a.get("id") if isinstance(a, dict) else "unknown"),
                    reason_code="MALFORMED_RECORD",
                    payload=a,
                    summary=summary,
                )
                continue
            aid = a["id"]
            uid = a.get("userId")
            if not uid or not session.get(User, uid):
                summary["invalidCounts"]["applications"] = summary["invalidCounts"].get("applications", 0) + 1
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="applications",
                    source_record_id=aid,
                    reason_code="ORPHAN_USER",
                    payload=a,
                    summary=summary,
                )
                continue
            org_id = f"org-{uid}"
            if not session.get(Organisation, org_id):
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="applications",
                    source_record_id=aid,
                    reason_code="ORPHAN_USER",
                    payload=a,
                    summary=summary,
                )
                continue
            if session.get(Application, aid):
                skip_apps += 1
                continue
            session.add(
                Application(
                    id=aid,
                    organisation_id=org_id,
                    created_by_user_id=uid,
                    user_id=uid,
                    product_name=a.get("productName") or "Product",
                    product_category=a.get("productCategory") or "",
                    manufacturer=a.get("manufacturer"),
                    model_number=a.get("modelNumber"),
                    country_of_origin=a.get("countryOfOrigin"),
                    country_of_manufacture=a.get("countryOfManufacture"),
                    certification_scheme=a.get("certificationScheme") or "Under Determination",
                    standard_code=a.get("standardCode") or "Under Determination",
                    standard_title=a.get("standardTitle") or "",
                    status=a.get("status") or "Documents Pending",
                    progress=int(a.get("progress") or 0),
                    current_stage=a.get("currentStage") or "Requirement Checklist & Documentation",
                    description=a.get("description"),
                    regulatory_profile_json=a.get("regulatoryProfile") or {},
                    version=int(a.get("version") or 1),
                )
            )
            session.flush()
            snap = a.get("regulatorySnapshot")
            if isinstance(snap, dict) and snap.get("snapshotId"):
                if not session.get(RegulatorySnapshot, snap["snapshotId"]):
                    session.add(
                        RegulatorySnapshot(
                            snapshot_id=snap["snapshotId"],
                            organisation_id=org_id,
                            application_id=aid,
                            standard_code=snap.get("standardCode") or "Under Determination",
                            standard_title=snap.get("standardTitle") or "",
                            certification_scheme=snap.get("certificationScheme") or "Under Determination",
                            scheme_id=snap.get("schemeId"),
                            scheme_version=snap.get("schemeVersion"),
                            air_status=snap.get("airStatus") or "DETERMINE_BY_SCHEME",
                            previous_snapshot_id=snap.get("previousSnapshotId"),
                            source_versions_json=snap.get("sourceVersions") or {},
                            checklist_titles_json=snap.get("checklistTitles") or [],
                            reason=snap.get("reason") or "Migrated snapshot",
                        )
                    )
            imp_apps += 1
        summary["importedCounts"]["applications"] = imp_apps
        summary["skippedCounts"]["applications"] = skip_apps

        # Requirements
        reqs_raw = db_data.get("requirements") or {}
        imp_reqs = skip_reqs = 0
        req_count_src = 0
        for aid, rlist in reqs_raw.items():
            if not isinstance(rlist, list):
                continue
            req_count_src += len(rlist)
            app_obj = session.get(Application, aid)
            if not app_obj:
                for r in rlist:
                    _quarantine_record(
                        session,
                        source_store="isense_db.json",
                        source_table="application_requirements",
                        source_record_id=str(r.get("id") if isinstance(r, dict) else aid),
                        reason_code="ORPHAN_APP",
                        payload={"applicationId": aid, "requirement": r},
                        summary=summary,
                    )
                continue
            for r in rlist:
                rid = r.get("id") if isinstance(r, dict) else None
                if not rid:
                    continue
                if session.get(ApplicationRequirement, rid):
                    skip_reqs += 1
                    continue
                session.add(
                    ApplicationRequirement(
                        id=rid,
                        organisation_id=app_obj.organisation_id,
                        application_id=aid,
                        title=r.get("title") or "Requirement",
                        description=r.get("description"),
                        status=r.get("status") or "pending",
                        document_status=r.get("documentStatus") or "NOT UPLOADED",
                        verification_status=r.get("verificationStatus") or "NOT UPLOADED",
                        source=r.get("source"),
                        section_ref=r.get("sectionRef"),
                    )
                )
                imp_reqs += 1
        summary["sourceCounts"]["requirements"] = req_count_src
        summary["importedCounts"]["requirements"] = imp_reqs
        summary["skippedCounts"]["requirements"] = skip_reqs
        session.flush()

        # Documents
        docs_raw = db_data.get("documents") or []
        summary["sourceCounts"]["documents"] = len(docs_raw)
        imp_docs = skip_docs = 0
        for d in docs_raw:
            did = d.get("id") if isinstance(d, dict) else None
            aid = d.get("applicationId") if isinstance(d, dict) else None
            if not did or not aid:
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="application_documents",
                    source_record_id=str(did or "unknown"),
                    reason_code="MALFORMED_RECORD",
                    payload=d,
                    summary=summary,
                )
                continue
            app_obj = session.get(Application, aid)
            if not app_obj:
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="application_documents",
                    source_record_id=did,
                    reason_code="ORPHAN_APP",
                    payload=d,
                    summary=summary,
                )
                continue
            if session.get(ApplicationDocument, did):
                skip_docs += 1
                continue
            req_id = d.get("requirementId")
            if req_id:
                req_exists = session.execute(
                    select(ApplicationRequirement).where(
                        ApplicationRequirement.application_id == aid,
                        ApplicationRequirement.id == req_id,
                    )
                ).scalar_one_or_none()
                if not req_exists:
                    req_id = None
            session.add(
                ApplicationDocument(
                    id=did,
                    organisation_id=app_obj.organisation_id,
                    application_id=aid,
                    requirement_id=req_id,
                    user_id=d.get("userId"),
                    name=d.get("name") or "",
                    file_name=d.get("fileName") or "",
                    storage_path=d.get("storagePath"),
                    sha256=d.get("sha256"),
                    file_size_bytes=int(d.get("fileSizeBytes") or 0),
                    status=d.get("status") or "Uploaded",
                    needs_re_review=bool(d.get("needsReReview", False)),
                    verified_by=d.get("verifiedBy"),
                    verified_at=d.get("verifiedAt"),
                    reviewer_notes=d.get("reviewerNotes"),
                    uploaded_at=d.get("uploadedAt"),
                )
            )
            imp_docs += 1
        summary["importedCounts"]["documents"] = imp_docs
        summary["skippedCounts"]["documents"] = skip_docs

        # Reviewer Assignments
        asg_raw = db_data.get("reviewerAssignments") or []
        summary["sourceCounts"]["reviewerAssignments"] = len(asg_raw)
        imp_asg = skip_asg = 0
        for a in asg_raw:
            asg_id = a.get("id") if isinstance(a, dict) else None
            if not asg_id:
                continue
            if not session.get(User, a.get("reviewerId", "")):
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="reviewer_assignments",
                    source_record_id=asg_id,
                    reason_code="ORPHAN_USER",
                    payload=a,
                    summary=summary,
                )
                continue
            if not session.get(Application, a.get("applicationId", "")):
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="reviewer_assignments",
                    source_record_id=asg_id,
                    reason_code="ORPHAN_APP",
                    payload=a,
                    summary=summary,
                )
                continue
            if session.get(ReviewerAssignment, asg_id):
                skip_asg += 1
                continue
            session.add(
                ReviewerAssignment(
                    id=asg_id,
                    reviewer_id=a["reviewerId"],
                    application_id=a["applicationId"],
                    assigned_by=a.get("assignedBy"),
                    status=a.get("status", "active"),
                    reassigned_from=a.get("reassignedFrom"),
                    note=a.get("note"),
                )
            )
            imp_asg += 1
        summary["importedCounts"]["reviewerAssignments"] = imp_asg
        summary["skippedCounts"]["reviewerAssignments"] = skip_asg

        # Application Activities
        acts_raw = db_data.get("activities") or []
        summary["sourceCounts"]["activities"] = len(acts_raw)
        imp_act = skip_act = 0
        for act in acts_raw:
            act_id = act.get("id") if isinstance(act, dict) else None
            if not act_id:
                continue
            app_obj = session.get(Application, act.get("applicationId", ""))
            if not app_obj:
                _quarantine_record(
                    session,
                    source_store="isense_db.json",
                    source_table="application_activities",
                    source_record_id=act_id,
                    reason_code="ORPHAN_APP",
                    payload=act,
                    summary=summary,
                )
                continue
            if session.get(ApplicationActivity, act_id):
                skip_act += 1
                continue
            summary_txt = act.get("title") or act.get("description") or act.get("type") or "activity"
            if act.get("title") and act.get("description"):
                summary_txt = f"{act['title']}: {act['description']}"
            session.add(
                ApplicationActivity(
                    id=act_id,
                    organisation_id=app_obj.organisation_id,
                    application_id=app_obj.id,
                    actor_id=None,
                    activity_type=act.get("type") or "general",
                    summary=summary_txt[:512],
                    metadata_json=act,
                    created_at=_parse_iso_or_fallback(act.get("timestamp"), getattr(app_obj, "created_at", None)),
                )
            )
            imp_act += 1
        summary["importedCounts"]["activities"] = imp_act
        summary["skippedCounts"]["activities"] = skip_act

        # 5. Regulatory Sources Registry JSON
        reg_path = os.path.join(storage_dir, "regulatory_sources_registry.json")
        if os.path.isfile(reg_path):
            with open(reg_path, "r", encoding="utf-8") as f:
                reg_data = json.load(f)
            sources = reg_data.get("sources") or {}
            summary["sourceCounts"]["regulatorySources"] = len(sources)
            imp_src = skip_src = 0
            for sid, rec in sources.items():
                if session.get(RegulatorySource, sid):
                    skip_src += 1
                    continue
                raw_verif = str(rec.get("verification_status") or "").strip().upper()
                norm_verif = "VERIFIED" if "VERIFIED" in raw_verif else "PENDING_VERIFICATION"
                session.add(
                    RegulatorySource(
                        source_id=sid,
                        document_title=rec.get("document_title") or sid,
                        document_category=rec.get("document_category") or "regulatory_standard",
                        official_source_url=rec.get("official_source_url"),
                        issuing_authority=rec.get("issuing_authority"),
                        standard_or_qco_ref=rec.get("standard_or_qco_ref"),
                        effective_date=rec.get("effective_date"),
                        verification_status=norm_verif,
                        status=rec.get("status") or "ACTIVE",
                        active=bool(rec.get("active", True)),
                        version=str(rec.get("version") or "1.0"),
                        metadata_json=rec,
                    )
                )
                session.flush()
                for hv in rec.get("historicalVersions") or []:
                    session.add(
                        RegulatorySourceVersion(
                            source_id=sid,
                            version=str(hv.get("version") or "1.0"),
                            snapshot_json=hv,
                        )
                    )
                imp_src += 1
            summary["importedCounts"]["regulatorySources"] = imp_src
            summary["skippedCounts"]["regulatorySources"] = skip_src

        # 6. SQLite Audit Trail (audit_trail.sqlite3)
        audit_db = os.path.join(storage_dir, "audit_trail.sqlite3")
        if os.path.isfile(audit_db):
            conn = sqlite3.connect(audit_db)
            conn.row_factory = sqlite3.Row
            try:
                for table_name, model_cls, key_name in [
                    ("business_audit_events", BusinessAuditEvent, "businessAuditEvents"),
                    ("security_events", SecurityEvent, "securityEvents"),
                ]:
                    rows = conn.execute(f"SELECT * FROM {table_name} ORDER BY seq ASC").fetchall()
                    summary["sourceCounts"][key_name] = len(rows)
                    imp_e = skip_e = 0
                    for r in rows:
                        exists = session.execute(select(model_cls).where(model_cls.event_id == r["event_id"])).scalar_one_or_none()
                        if exists:
                            skip_e += 1
                            continue
                        session.add(
                            model_cls(
                                event_id=r["event_id"],
                                event_type=r["event_type"],
                                event_category=r["event_category"],
                                timestamp=r["timestamp"],
                                created_epoch=float(r["created_epoch"]),
                                actor_id=r["actor_id"],
                                actor_role=r["actor_role"],
                                target_type=r["target_type"],
                                target_id=r["target_id"],
                                application_id=r["application_id"],
                                document_id=r["document_id"],
                                action=r["action"],
                                outcome=r["outcome"],
                                severity=r["severity"],
                                source=r["source"],
                                correlation_id=r["correlation_id"],
                                ip_address=r["ip_address"],
                                user_agent=r["user_agent"],
                                change_summary=r["change_summary"],
                                before_state_json=r["before_state_json"],
                                after_state_json=r["after_state_json"],
                                metadata_json=r["metadata_json"],
                                retention_category=r["retention_category"],
                                hash_version="LEGACY_CENTRAL_V1",
                                prev_hash=r["prev_hash"],
                                event_hash=r["event_hash"],
                            )
                        )
                        imp_e += 1
                    summary["importedCounts"][key_name] = imp_e
                    summary["skippedCounts"][key_name] = skip_e
                session.flush()

                alerts_rows = conn.execute("SELECT * FROM security_alerts").fetchall()
                summary["sourceCounts"]["securityAlerts"] = len(alerts_rows)
                imp_al = skip_al = 0
                for r in alerts_rows:
                    if session.get(SecurityAlert, r["id"]):
                        skip_al += 1
                        continue
                    session.add(
                        SecurityAlert(
                            id=r["id"],
                            alert_type=r["alert_type"],
                            title=r["title"],
                            severity=r["severity"],
                            actor_id=r["actor_id"],
                            correlation_id=r["correlation_id"],
                            details_json=json.loads(r["details_json"] or "{}"),
                            created_at=r["created_at"],
                            created_epoch=float(r["created_epoch"]),
                            acknowledged=bool(r["acknowledged"]),
                            status=r["status"],
                            assigned_to=r["assigned_to"],
                            resolution_note=r["resolution_note"],
                            resolved_at=r["resolved_at"],
                            version=int(r["version"] if "version" in r.keys() else 1),
                        )
                    )
                    imp_al += 1
                summary["importedCounts"]["securityAlerts"] = imp_al
                summary["skippedCounts"]["securityAlerts"] = skip_al
                session.flush()

                notif_rows = conn.execute("SELECT * FROM security_notifications").fetchall()
                summary["sourceCounts"]["securityNotifications"] = len(notif_rows)
                imp_n = skip_n = 0
                for r in notif_rows:
                    if session.get(SecurityNotification, r["id"]) or not session.get(SecurityAlert, r["alert_id"]):
                        skip_n += 1
                        continue
                    session.add(
                        SecurityNotification(
                            id=r["id"],
                            alert_id=r["alert_id"],
                            recipient=r["recipient"],
                            channel=r["channel"],
                            status=r["status"],
                            attempts=int(r["attempts"]),
                            last_error=r["last_error"],
                            created_at=r["created_at"],
                            delivered_at=r["delivered_at"],
                        )
                    )
                    imp_n += 1
                summary["importedCounts"]["securityNotifications"] = imp_n
                summary["skippedCounts"]["securityNotifications"] = skip_n

                holds_rows = conn.execute("SELECT * FROM legal_holds").fetchall()
                summary["sourceCounts"]["legalHolds"] = len(holds_rows)
                imp_h = skip_h = 0
                for r in holds_rows:
                    if session.get(LegalHold, r["id"]):
                        skip_h += 1
                        continue
                    ttype = str(r["target_type"] or "").strip()
                    tid = str(r["target_id"] or "").strip()
                    fk_kwargs: Dict[str, Any] = {}
                    valid_target = False
                    if ttype == "organisation" and session.get(Organisation, tid):
                        fk_kwargs["organisation_id"] = tid
                        valid_target = True
                    elif ttype == "user" and session.get(User, tid):
                        fk_kwargs["user_id"] = tid
                        valid_target = True
                    elif ttype == "application" and session.get(Application, tid):
                        fk_kwargs["application_id"] = tid
                        valid_target = True
                    elif ttype == "document" and session.get(ApplicationDocument, tid):
                        fk_kwargs["document_id"] = tid
                        valid_target = True
                    elif ttype == "business_audit_event" and session.execute(select(BusinessAuditEvent).where(BusinessAuditEvent.event_id == tid)).scalar_one_or_none():
                        fk_kwargs["business_audit_event_id"] = tid
                        valid_target = True
                    elif ttype == "security_event" and session.execute(select(SecurityEvent).where(SecurityEvent.event_id == tid)).scalar_one_or_none():
                        fk_kwargs["security_event_id"] = tid
                        valid_target = True
                    if not valid_target:
                        _quarantine_record(
                            session,
                            source_store="audit_trail.sqlite3",
                            source_table="legal_holds",
                            source_record_id=r["id"],
                            reason_code="MALFORMED_RECORD",
                            payload=dict(r),
                            summary=summary,
                        )
                        continue
                    session.add(
                        LegalHold(
                            id=r["id"],
                            target_type=ttype,
                            target_id=tid,
                            reason=r["reason"],
                            placed_by=r["placed_by"],
                            created_at=r["created_at"],
                            active=bool(r["active"]),
                            **fk_kwargs,
                        )
                    )
                    imp_h += 1
                summary["importedCounts"]["legalHolds"] = imp_h
                summary["skippedCounts"]["legalHolds"] = skip_h
            finally:
                conn.close()

        # 6a2. RAG Conversations JSON (conversations.json)
        conv_path = os.path.join(storage_dir, "conversations.json")
        if os.path.isfile(conv_path):
            with open(conv_path, "r", encoding="utf-8") as f:
                conv_data = json.load(f) or {}
            summary["sourceCounts"]["ragConversations"] = len(conv_data)
            imp_rc = skip_rc = imp_rm = 0
            for cid, crec in conv_data.items():
                if not isinstance(crec, dict):
                    continue
                uid = crec.get("user_id")
                user_obj = session.get(User, uid) if uid else None
                if not user_obj:
                    _quarantine_record(
                        session,
                        source_store="conversations.json",
                        source_table="rag_conversations",
                        source_record_id=cid,
                        reason_code="ORPHAN_USER",
                        payload=crec,
                        summary=summary,
                    )
                    continue
                if session.get(RagConversation, cid):
                    skip_rc += 1
                    continue
                mem = session.execute(
                    select(OrganisationMembership).where(OrganisationMembership.user_id == user_obj.id).limit(1)
                ).scalar_one_or_none()
                title = crec.get("product_name") or crec.get("current_product") or crec.get("candidate_title") or crec.get("current_intent") or cid
                session.add(
                    RagConversation(
                        id=cid,
                        user_id=user_obj.id,
                        organisation_id=mem.organisation_id if mem else None,
                        title=str(title)[:255],
                        created_at=crec.get("created_at") or _now_iso(),
                        updated_at=crec.get("updated_at") or crec.get("created_at") or _now_iso(),
                    )
                )
                session.flush()
                imp_rc += 1
                for idx, trn in enumerate(crec.get("turns") or []):
                    if not isinstance(trn, dict):
                        continue
                    mid = trn.get("id") or f"{cid}-msg-{idx}"
                    if session.get(RagMessage, mid):
                        continue
                    session.add(
                        RagMessage(
                            id=mid,
                            conversation_id=cid,
                            user_id=user_obj.id,
                            role=trn.get("role") or "user",
                            content=trn.get("content") or "",
                            citations_json=trn.get("citations") or {},
                            created_at=trn.get("timestamp") or crec.get("created_at") or _now_iso(),
                        )
                    )
                    imp_rm += 1
            summary["importedCounts"]["ragConversations"] = imp_rc
            summary["skippedCounts"]["ragConversations"] = skip_rc
            summary["importedCounts"]["ragMessages"] = imp_rm

        # 6a3. WhatsApp Questionnaire Sessions JSON
        wa_q_path = os.path.join(storage_dir, "whatsapp_questionnaire_sessions.json")
        if os.path.isfile(wa_q_path):
            with open(wa_q_path, "r", encoding="utf-8") as f:
                wa_q_data = json.load(f) or {}
            summary["sourceCounts"]["whatsappQuestionnaireSessions"] = len(wa_q_data)
            imp_wq = skip_wq = 0
            for phone_key, qrec in wa_q_data.items():
                if not isinstance(qrec, dict):
                    continue
                if session.get(WhatsappQuestionnaireSession, phone_key):
                    skip_wq += 1
                    continue
                norm_candidates = [phone_key, f"+{phone_key.lstrip('+')}"]
                link_obj = session.execute(
                    select(WhatsappLink).where(WhatsappLink.phone_number.in_(norm_candidates)).limit(1)
                ).scalar_one_or_none()
                session.add(
                    WhatsappQuestionnaireSession(
                        sender_phone=phone_key,
                        user_id=link_obj.user_id if link_obj else None,
                        current_step=str(qrec.get("index", 0)),
                        state_json=qrec,
                        expires_at=qrec.get("expires_at"),
                        created_at=_parse_iso_or_fallback(qrec.get("created_at")),
                        updated_at=_now_iso(),
                    )
                )
                imp_wq += 1
            summary["importedCounts"]["whatsappQuestionnaireSessions"] = imp_wq
            summary["skippedCounts"]["whatsappQuestionnaireSessions"] = skip_wq

        # 6b. SQLite Legacy Audit Store (audit_trail.sqlite3 -> audit_events & audit_actor_labels)
        legacy_audit_db = os.path.join(storage_dir, "audit_trail.sqlite3")
        if os.path.isfile(legacy_audit_db):
            conn = sqlite3.connect(legacy_audit_db)
            conn.row_factory = sqlite3.Row
            try:
                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "audit_events" in tables:
                    aud_rows = conn.execute("SELECT * FROM audit_events ORDER BY seq ASC").fetchall()
                    summary["sourceCounts"]["auditEvents"] = len(aud_rows)
                    imp_a = skip_a = 0
                    for r in aud_rows:
                        if session.execute(select(AuditEvent).where(AuditEvent.id == r["id"])).scalar_one_or_none():
                            skip_a += 1
                            continue
                        session.add(
                            AuditEvent(
                                seq=int(r["seq"]),
                                id=r["id"],
                                idempotency_key=r["idempotency_key"] if "idempotency_key" in r.keys() else None,
                                timestamp=r["timestamp"],
                                created_epoch=float(r["created_epoch"]),
                                actor_id=r["actor_id"],
                                actor_role=r["actor_role"],
                                action=r["action"],
                                target_type=r["target_type"],
                                target_id=str(r["target_id"]),
                                outcome=r["result"],
                                metadata_json=r["details_json"] or "{}",
                                hash_version="LEGACY_AUDIT_STORE_V1",
                                prev_hash=r["prev_hash"],
                                event_hash=r["event_hash"],
                            )
                        )
                        imp_a += 1
                    session.flush()
                    if imp_a > 0:
                        session.execute(
                            text("SELECT setval(pg_get_serial_sequence('audit_events', 'seq'), COALESCE((SELECT MAX(seq) FROM audit_events), 1), true)")
                        )
                    summary["importedCounts"]["auditEvents"] = imp_a
                    summary["skippedCounts"]["auditEvents"] = skip_a

                if "audit_actor_labels" in tables:
                    lbl_rows = conn.execute("SELECT * FROM audit_actor_labels").fetchall()
                    summary["sourceCounts"]["auditActorLabels"] = len(lbl_rows)
                    imp_lbl = skip_lbl = 0
                    for r in lbl_rows:
                        if session.get(AuditActorLabel, r["actor_id"]):
                            skip_lbl += 1
                            continue
                        session.add(
                            AuditActorLabel(
                                actor_id=r["actor_id"],
                                display_label=r["display_label"],
                                pseudonymised=False,
                                updated_at=r["updated_at"],
                            )
                        )
                        imp_lbl += 1
                    summary["importedCounts"]["auditActorLabels"] = imp_lbl
                    summary["skippedCounts"]["auditActorLabels"] = skip_lbl
            finally:
                conn.close()

        # 6c. Reconcile legacy JSON auditLogs (isense_db.json) after audit_events
        json_audits = db_data.get("auditLogs") or []
        summary["sourceCounts"]["legacyJsonAuditLogs"] = len(json_audits)
        skip_ja = quar_ja = 0
        for al in json_audits:
            aid = al.get("id") if isinstance(al, dict) else None
            if not aid:
                continue
            exists_in_ae = session.execute(select(AuditEvent.id).where(AuditEvent.id == aid)).scalar_one_or_none()
            if exists_in_ae:
                skip_ja += 1
                continue
            _quarantine_record(
                session,
                source_store="isense_db.json",
                source_table="auditLogs",
                source_record_id=aid,
                reason_code="MALFORMED_RECORD",
                payload={**al, "quarantineReason": "LEGACY_JSON_AUDIT_UNHASHED"},
                summary=summary,
            )
            quar_ja += 1
        summary["skippedCounts"]["legacyJsonAuditLogs"] = skip_ja
        summary["quarantinedCounts"]["legacyJsonAuditLogs"] = quar_ja

        # 7. SQLite Registration & Tombstones (registration.sqlite3)
        reg_db = os.path.join(storage_dir, "registration.sqlite3")
        if os.path.isfile(reg_db):
            conn = sqlite3.connect(reg_db)
            conn.row_factory = sqlite3.Row
            try:
                tomb_rows = conn.execute("SELECT * FROM account_deletions").fetchall()
                summary["sourceCounts"]["accountTombstones"] = len(tomb_rows)
                imp_t = skip_t = 0
                seen_tomb_uids = set()
                for r in tomb_rows:
                    uid_t = r["user_id"]
                    if uid_t in seen_tomb_uids or session.get(AccountTombstone, uid_t):
                        skip_t += 1
                        continue
                    seen_tomb_uids.add(uid_t)
                    session.add(
                        AccountTombstone(
                            user_id=uid_t,
                            deletion_id=r["deletion_id"],
                            status=r["status"],
                            started_at=r["started_at"],
                            completed_at=r["completed_at"],
                        )
                    )
                    session.flush()
                    imp_t += 1
                summary["importedCounts"]["accountTombstones"] = imp_t
                summary["skippedCounts"]["accountTombstones"] = skip_t
            finally:
                conn.close()

        # 8. SQLite WhatsApp Links (whatsapp_links.sqlite3)
        wa_db = os.path.join(storage_dir, "whatsapp_links.sqlite3")
        if os.path.isfile(wa_db):
            conn = sqlite3.connect(wa_db)
            conn.row_factory = sqlite3.Row
            try:
                wa_rows = conn.execute(
                    "SELECT * FROM whatsapp_links ORDER BY CASE WHEN status = 'connected' THEN 0 ELSE 1 END, updated_at DESC"
                ).fetchall()
                summary["sourceCounts"]["whatsappLinks"] = len(wa_rows)
                imp_w = skip_w = 0
                seen_wa_phones = set()
                for r in wa_rows:
                    phone_w = r["phone_number"]
                    if (
                        session.get(WhatsappLink, r["id"])
                        or phone_w in seen_wa_phones
                        or session.execute(select(WhatsappLink).where(WhatsappLink.phone_number == phone_w)).scalar_one_or_none()
                    ):
                        skip_w += 1
                        continue
                    seen_wa_phones.add(phone_w)
                    session.add(
                        WhatsappLink(
                            id=r["id"],
                            user_id=r["user_id"],
                            phone_number=phone_w,
                            verified=bool(r["verified"]),
                            status=r["status"],
                            linked_at=r["linked_at"],
                            last_message_at=r["last_message_at"],
                            created_at=r["created_at"],
                            updated_at=r["updated_at"],
                        )
                    )
                    session.flush()
                    imp_w += 1
                summary["importedCounts"]["whatsappLinks"] = imp_w
                summary["skippedCounts"]["whatsappLinks"] = skip_w
            finally:
                conn.close()

    with get_db() as session:
        synced_seqs = _sync_serial_sequences(session)
        audit_chain_res = PostgresRepository.verify_hash_chain(session, "AUDIT_EVENTS")
        biz_chain_res = PostgresRepository.verify_hash_chain(session, "BUSINESS")
        sec_chain_res = PostgresRepository.verify_hash_chain(session, "SECURITY")
        uploads_manifest = _verify_uploads_manifest(session, storage_dir)

        summary["integrityChecks"] = {
            "organisationsTotal": session.execute(select(func.count()).select_from(Organisation)).scalar_one(),
            "usersTotal": session.execute(select(func.count()).select_from(User)).scalar_one(),
            "applicationsTotal": session.execute(select(func.count()).select_from(Application)).scalar_one(),
            "requirementsTotal": session.execute(select(func.count()).select_from(ApplicationRequirement)).scalar_one(),
            "documentsTotal": session.execute(select(func.count()).select_from(ApplicationDocument)).scalar_one(),
            "auditEventsTotal": session.execute(select(func.count()).select_from(AuditEvent)).scalar_one(),
            "businessAuditTotal": session.execute(select(func.count()).select_from(BusinessAuditEvent)).scalar_one(),
            "securityEventsTotal": session.execute(select(func.count()).select_from(SecurityEvent)).scalar_one(),
            "quarantineOpenTotal": session.execute(
                select(func.count()).select_from(MigrationQuarantine).where(MigrationQuarantine.status == "OPEN")
            ).scalar_one(),
            "sequencesSynced": synced_seqs,
            "auditChains": {
                "auditEvents": audit_chain_res,
                "businessAudit": biz_chain_res,
                "securityEvents": sec_chain_res,
            },
            "uploadsManifest": uploads_manifest,
        }

    return summary


if __name__ == "__main__":
    storage = os.getenv("ISENSE_STORAGE_DIR", os.path.join(os.path.dirname(__file__), "storage"))
    print(json.dumps(run_migration(storage_dir=storage), indent=2))
