import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from rag.ingestion import parse_markdown_with_frontmatter


GOVERNANCE_METADATA_FIELDS = [
    "official_source_url",
    "issuing_authority",
    "standard_or_qco_ref",
    "publication_date",
    "effective_date",
    "amendment_info",
    "last_verified_date",
]


def _sha256_file(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for block in iter(lambda: f.read(8192), b""):
            h.update(block)
    return h.hexdigest()


class RegulatorySourceRegistry:
    """
    Maintains a traceable, version-preserving governance registry of regulatory source files.
    Missing metadata is recorded explicitly as None/unverified and never fabricated.
    """

    def __init__(self, storage_dir: str, registry_filename: str = "regulatory_sources_registry.json"):
        self.storage_dir = storage_dir
        self.registry_path = os.path.join(storage_dir, registry_filename)
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.registry_path):
            try:
                with open(self.registry_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict) and isinstance(loaded.get("sources"), dict):
                    return loaded
            except Exception:
                pass
        return {
            "schemaVersion": "1.0",
            "updatedAt": None,
            "catalogueBoundary": (
                "BIS_Published_Indian_Standards_Index.csv is catalogue_metadata_only "
                "and cannot independently establish QCO applicability or scope."
            ),
            "sources": {},
        }

    def _save(self) -> None:
        os.makedirs(self.storage_dir, exist_ok=True)
        tmp_path = self.registry_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self.registry_path)

    def sync_from_directory(self, directory: str) -> Dict[str, Any]:
        if not os.path.isdir(directory):
            return self.get_inventory_report()

        now = datetime.now(timezone.utc).isoformat()
        sources = self.data.setdefault("sources", {})
        seen_files = set()

        for fname in sorted(os.listdir(directory)):
            fpath = os.path.join(directory, fname)
            if not os.path.isfile(fpath):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in {".md", ".markdown", ".txt", ".pdf", ".docx", ".json"}:
                continue

            seen_files.add(fname)
            checksum = _sha256_file(fpath)
            meta: Dict[str, Any] = {}
            if ext in {".md", ".markdown"}:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    meta, _ = parse_markdown_with_frontmatter(f.read())

            source_id = str(meta.get("document_id") or f"DOC-{os.path.splitext(fname)[0].upper()}")
            existing = sources.get(source_id)
            history: List[Dict[str, Any]] = []
            if isinstance(existing, dict):
                history = list(existing.get("historicalVersions") or [])
                prev_hash = existing.get("sha256_checksum")
                prev_ver = existing.get("version")
                if prev_hash and prev_hash != checksum:
                    snapshot = {k: v for k, v in existing.items() if k != "historicalVersions"}
                    snapshot["status"] = "SUPERSEDED"
                    snapshot["supersededAt"] = now
                    history.append(snapshot)
                elif prev_ver and meta.get("version") and prev_ver != str(meta.get("version")):
                    snapshot = {k: v for k, v in existing.items() if k != "historicalVersions"}
                    snapshot["status"] = "SUPERSEDED"
                    snapshot["supersededAt"] = now
                    history.append(snapshot)

            doc_category = meta.get("document_category") or (
                "statutory_framework" if "framework" in fname.lower() or "scheme" in fname.lower() or "financial" in fname.lower()
                else "regulatory_standard"
            )
            record = {
                "source_id": source_id,
                "filename": fname,
                "document_title": meta.get("standard_title") or meta.get("document_title") or os.path.splitext(fname)[0].replace("_", " "),
                "document_category": doc_category,
                "official_source_url": meta.get("source_url") or None,
                "issuing_authority": meta.get("authority") or None,
                "standard_or_qco_ref": meta.get("standard_code") or None,
                "publication_date": meta.get("publication_date") or None,
                "effective_date": meta.get("effective_date") or None,
                "amendment_info": meta.get("amendment_info") or None,
                "last_verified_date": meta.get("last_verified_date") or None,
                "version": str(meta.get("version") or "1.0"),
                "sha256_checksum": checksum,
                "status": str(meta.get("status") or "ACTIVE").upper(),
                "verification_status": meta.get("verification_status") or "unverified",
                "recorded_at": now,
                "historicalVersions": history,
            }
            record["missingMetadataFields"] = [
                field for field in GOVERNANCE_METADATA_FIELDS if not record.get(field)
            ]
            sources[source_id] = record

        self.data["updatedAt"] = now
        self._save()
        return self.get_inventory_report()

    def get_inventory_report(self) -> Dict[str, Any]:
        sources_list = list(self.data.get("sources", {}).values())
        missing_counts: Dict[str, int] = {}
        for s in sources_list:
            for mf in s.get("missingMetadataFields", []):
                missing_counts[mf] = missing_counts.get(mf, 0) + 1

        return {
            "totalSources": len(sources_list),
            "activeCount": sum(1 for s in sources_list if s.get("status") == "ACTIVE"),
            "supersededCount": sum(1 for s in sources_list if s.get("status") == "SUPERSEDED"),
            "underReviewCount": sum(1 for s in sources_list if s.get("status") == "UNDER_REVIEW"),
            "verifiedCount": sum(1 for s in sources_list if s.get("verification_status") == "verified_official_record"),
            "unverifiedCount": sum(1 for s in sources_list if s.get("verification_status") != "verified_official_record"),
            "missingMetadataSummary": missing_counts,
            "catalogueBoundary": self.data.get("catalogueBoundary"),
            "sources": sources_list,
        }
