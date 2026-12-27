"""Intelligent product autocomplete and contextual auto-fill service for ISense."""
from __future__ import annotations

import difflib
import json
import logging
import re
import time
from threading import Lock
from typing import Any, Dict, List, Optional

from rag.llm_provider import GeminiLLMProvider, mask_secret
from rag.standard_detector import detect_bis_standard_structured

logger = logging.getLogger("isense_product_autocomplete")

# Controlled BIS product-category mapping (never invents manufacturer or origin).
CONTROLLED_PRODUCT_CATALOG: List[Dict[str, Any]] = [
    {
        "productName": "Laptop",
        "aliases": ["laptop", "notebook computer", "portable computer"],
        "category": "Information Technology Equipment",
        "description": "Portable personal computer powered by AC adapter or internal rechargeable battery.",
        "scheme": "CRS (Scheme II)",
        "standards": ["IS 13252 (Part 1) : 2010"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "LED Bulb",
        "aliases": ["led bulb", "led lamp", "self-ballasted led lamp"],
        "category": "Lighting & Luminaires",
        "description": "Self-ballasted LED lamp with integrated driver for general domestic or commercial lighting.",
        "scheme": "CRS (Scheme II)",
        "standards": ["IS 16102 (Part 1) : 2012"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Mobile Phone",
        "aliases": ["mobile phone", "smartphone", "cellular phone"],
        "category": "Information Technology Equipment",
        "description": "Handheld cellular communication device with rechargeable lithium battery.",
        "scheme": "CRS (Scheme II)",
        "standards": ["IS 13252 (Part 1) : 2010", "IS 16046 (Part 2) : 2018"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Electric Fan",
        "aliases": ["electric fan", "ceiling fan", "bldc fan", "table fan"],
        "category": "Household Electrical Appliances",
        "description": "Electrically operated air-circulation fan for domestic or commercial use.",
        "scheme": "ISI Mark (Scheme I)",
        "standards": ["IS 374 : 2019"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Solar Panel",
        "aliases": ["solar panel", "pv module", "photovoltaic module", "solar pv"],
        "category": "Solar & Renewable Energy",
        "description": "Photovoltaic module converting solar radiation into DC electrical power.",
        "scheme": "CRS (Scheme II)",
        "standards": ["IS 14286", "IS 61730 (Part 1)"],
        "verification": "catalogue_or_guidance_only",
    },
    {
        "productName": "Solar Inverter",
        "aliases": ["solar inverter", "pv inverter", "grid-tied inverter"],
        "category": "Solar & Renewable Energy",
        "description": "Power converter for photovoltaic systems converting DC array power to AC.",
        "scheme": "CRS (Scheme II)",
        "standards": ["IS 16221 (Part 2) : 2015", "IS 16169 : 2014"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Motorcycle Helmet",
        "aliases": ["motorcycle helmet", "protective helmet", "two-wheeler helmet", "crash headgear"],
        "category": "Automotive & Personal Protective Equipment",
        "description": "Protective headgear designed for two-wheeler riders.",
        "scheme": "ISI Mark (Scheme I)",
        "standards": ["IS 4151 : 2020"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Washing Machine",
        "aliases": ["washing machine", "clothes washer", "laundry appliance"],
        "category": "Household Electrical Appliances",
        "description": "Electrically operated household appliance for washing textiles.",
        "scheme": "Requires verification (IS 302 series)",
        "standards": [],
        "verification": "category_mapping_only",
    },
    {
        "productName": "Lithium-Ion Battery / Power Bank",
        "aliases": ["lithium battery", "power bank", "li-ion cell", "secondary lithium cell"],
        "category": "Batteries & Energy Storage",
        "description": "Portable sealed secondary lithium cell or battery pack.",
        "scheme": "CRS (Scheme II)",
        "standards": ["IS 16046 (Part 2) : 2018"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "EV Charger",
        "aliases": ["ev charger", "evse", "electric vehicle charger", "charging station"],
        "category": "Electric Vehicles & Clean Mobility",
        "description": "Conductive electric vehicle supply equipment (EVSE) for charging electric road vehicles.",
        "scheme": "Requires verification",
        "standards": ["IS 17017 (Part 1) : 2018"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Plug & Socket Outlet",
        "aliases": ["plug", "socket", "power plug", "wall socket"],
        "category": "Electrical Accessories",
        "description": "AC electrical plug or socket-outlet for domestic and similar general purposes.",
        "scheme": "ISI Mark (Scheme I)",
        "standards": ["IS 1293 : 2019"],
        "verification": "verified_regulatory_mapping",
    },
    {
        "productName": "Remote-Controlled Children's Toy Car",
        "aliases": ["remote car", "remote control car", "remote-controlled car", "rc toy car", "toy rc car", "remote controlled toy car"],
        "category": "Consumer Goods & Toys",
        "description": "Battery-powered remote-controlled toy car intended for children under 14 years of age.",
        "scheme": "Toys QCO / ISI Mark Scheme (confirm scope & current edition)",
        "standards": ["IS 9873 (Part 1) : 2019", "IS 15644 : 2006"],
        "applicability": "POTENTIALLY APPLICABLE",
        "verification": "conditional_toy_candidate",
    },
    {
        "productName": "RC Hobby Vehicle (Adult / Scale Model)",
        "aliases": ["remote car", "remote control car", "rc car", "rc hobby vehicle", "hobby rc car", "scale model car"],
        "category": "Hobby & Scale Models",
        "description": "Radio-controlled hobby or collector scale model vehicle intended for users aged 14+ (not a children's toy).",
        "scheme": "Requires scope verification (excluded from IS 15644 adult collector scale models)",
        "standards": [],
        "applicability": "INSUFFICIENT EVIDENCE",
        "verification": "requires_scope_confirmation",
    },
    {
        "productName": "Automotive Remote-Control Accessory",
        "aliases": ["remote car", "car remote", "automotive remote control", "car key fob", "car remote accessory"],
        "category": "Automotive Electronics & Accessories",
        "description": "Electronic remote-control transmitter or keyless accessory for automotive vehicles.",
        "scheme": "Requires verification (AIS / WPC / BIS applicability depends on RF & vehicle spec)",
        "standards": [],
        "applicability": "INSUFFICIENT EVIDENCE",
        "verification": "requires_scope_confirmation",
    },
]


def _normalize_typo_similarity(query: str, alias: str) -> float:
    """Controlled similarity score for typo tolerance (e.g. 'remort car' -> 'remote car')."""
    q = " ".join((query or "").lower().split())
    a = " ".join((alias or "").lower().split())
    if not q or not a:
        return 0.0
    if q in a or a in q:
        return 1.0
    q_words = q.split()
    a_words = a.split()
    if len(q_words) == len(a_words):
        ratios = [difflib.SequenceMatcher(None, qw, aw).ratio() for qw, aw in zip(q_words, a_words)]
        if min(ratios) >= 0.65 and (sum(ratios) / len(ratios)) >= 0.80:
            return sum(ratios) / len(ratios)
    return difflib.SequenceMatcher(None, q, a).ratio()


class ProductAutocompleteService:
    """Combines user records, BIS metadata, controlled category map, and optional Gemini."""

    def __init__(self, rag_engine: Any, cache_ttl_seconds: int = 300):
        self.rag_engine = rag_engine
        self.cache_ttl_seconds = cache_ttl_seconds
        self._cache: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}
        self._rate_limits: Dict[str, List[float]] = {}
        self._lock = Lock()

    def check_rate_limit(self, user_id: str, max_per_minute: int = 60) -> bool:
        now = time.time()
        with self._lock:
            timestamps = [t for t in self._rate_limits.get(user_id, []) if now - t < 60.0]
            if len(timestamps) >= max_per_minute:
                self._rate_limits[user_id] = timestamps
                return False
            timestamps.append(now)
            self._rate_limits[user_id] = timestamps
            return True

    def _lookup_standards_for_term(self, term: str) -> List[Dict[str, Any]]:
        standards: List[Dict[str, Any]] = []
        seen = set()

        # 1. Indexed regulatory chunks (verified)
        try:
            hits = self.rag_engine.retrieve_with_scores(term, top_k=3)
            for h in hits:
                code = h.chunk.standard_code
                if code and code not in seen and "Act" not in code and "Regulations" not in code:
                    seen.add(code)
                    standards.append({
                        "standardCode": code,
                        "standardTitle": h.chunk.standard_title,
                        "verification": "verified_regulatory_evidence",
                        "sourceUrl": h.chunk.source_url,
                    })
        except Exception:
            pass

        # 2. BIS CSV catalogue (metadata only — unconfirmed applicability)
        try:
            cat = getattr(self.rag_engine, "catalogue", None)
            if cat:
                for row in cat.search(term, top_k=3):
                    code = str(row.get("is_number") or "").strip()
                    if code and code not in seen:
                        seen.add(code)
                        standards.append({
                            "standardCode": code,
                            "standardTitle": str(row.get("title") or ""),
                            "verification": "catalogue_metadata_only",
                            "sourceUrl": str(row.get("source_url") or ""),
                        })
        except Exception:
            pass

        return standards[:4]

    def _gemini_supplement(self, query: str) -> Optional[Dict[str, Any]]:
        provider = getattr(self.rag_engine, "llm_provider", None)
        if not isinstance(provider, GeminiLLMProvider) or provider.client is None:
            return None

        prompt = (
            "You are a BIS product classification helper. Given ONLY the product query below, "
            "return a single JSON object with keys: productName, category, description, searchTerms (list of 1-3 short strings), "
            "and candidateScheme (string or null).\n"
            "STRICT RULES:\n"
            "- Never invent manufacturer, brand, countryOfOrigin, model number, or electrical/technical ratings.\n"
            "- Never claim a standard is compulsory.\n"
            "- Keep description to one short, factual, provisional sentence.\n"
            "- Output valid JSON only, no markdown fences.\n"
            f"Product query: {query}"
        )
        try:
            gen_res = provider.generate_raw(
                prompt,
                max_output_tokens=220,
                temperature=0.1,
                response_mime_type="application/json",
            )
            if not gen_res.is_success:
                return None
            raw = (gen_res.text or "").strip()
            if not raw:
                return None
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return None
            p_name = str(parsed.get("productName") or query).strip()[:100]
            p_cat = str(parsed.get("category") or "General Manufactured Goods").strip()[:80]
            p_desc = str(parsed.get("description") or "").strip()[:240]
            terms = [str(t).strip() for t in (parsed.get("searchTerms") or [p_name]) if str(t).strip()]
            stds = self._lookup_standards_for_term(" ".join(terms[:2]) or p_name)
            return {
                "id": f"ai-{re.sub(r'[^a-z0-9]+', '-', p_name.lower()).strip('-')}",
                "productName": p_name,
                "category": p_cat,
                "manufacturer": None,
                "countryOfOrigin": None,
                "description": p_desc or f"Provisional classification for {p_name}. Please review and refine.",
                "applicableStandards": stds,
                "certificationScheme": str(parsed.get("candidateScheme") or "Requires verification"),
                "source": "gemini_ai_suggestion",
                "isVerified": False,
                "fieldProvenance": {
                    "productName": "ai_suggestion",
                    "category": "ai_suggestion",
                    "description": "ai_suggestion",
                    "manufacturer": "unverified",
                    "countryOfOrigin": "unverified",
                    "applicableStandards": "catalogue_metadata_only" if stds else "unverified",
                    "certificationScheme": "ai_suggestion",
                },
            }
        except Exception as exc:
            logger.warning(f"Gemini autocomplete supplement failed: {mask_secret(str(exc))[:100]}")
            return None

    def suggest(
        self,
        query: str,
        user_id: str,
        user_applications: List[Dict[str, Any]],
        allow_gemini: bool = True,
    ) -> List[Dict[str, Any]]:
        clean_q = " ".join((query or "").strip().split())
        if len(clean_q) < 2:
            return []

        cache_key = f"{user_id}:{clean_q.lower()}"
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and now - cached[0] < self.cache_ttl_seconds:
                return cached[1]

        q_lower = clean_q.lower()
        suggestions: List[Dict[str, Any]] = []
        seen_names = set()

        # Priority 1: Existing authenticated user's ISense application records (verified manufacturer/origin)
        for app in user_applications:
            p_name = str(app.get("productName") or "").strip()
            p_cat = str(app.get("productCategory") or "").strip()
            if not p_name:
                continue
            if q_lower in p_name.lower() or q_lower in p_cat.lower():
                key = p_name.lower()
                if key in seen_names:
                    continue
                seen_names.add(key)
                std_code = str(app.get("standardCode") or "").strip()
                stds = []
                if std_code and std_code != "Under Determination":
                    stds.append({
                        "standardCode": std_code,
                        "standardTitle": str(app.get("standardTitle") or ""),
                        "verification": "verified_application_record",
                        "sourceUrl": "",
                    })
                mfg = str(app.get("manufacturer") or "").strip() or None
                origin = str(app.get("countryOfOrigin") or "").strip() or None
                suggestions.append({
                    "id": f"app-{app.get('id', len(suggestions))}",
                    "productName": p_name,
                    "category": p_cat or "General",
                    "manufacturer": mfg,
                    "countryOfOrigin": origin,
                    "description": str(app.get("description") or "").strip()[:240],
                    "applicableStandards": stds,
                    "certificationScheme": None,
                    "source": "existing_application",
                    "isVerified": True,
                    "fieldProvenance": {
                        "productName": "verified",
                        "category": "verified",
                        "description": "verified" if app.get("description") else "unverified",
                        "manufacturer": "verified" if mfg else "unverified",
                        "countryOfOrigin": "verified" if origin else "unverified",
                        "applicableStandards": "verified" if stds else "unverified",
                        "certificationScheme": "unverified",
                    },
                })

        # Priority 2 & 3: Controlled product-category mapping + typo-tolerant alias match
        scored_catalog: List[tuple[float, bool, Dict[str, Any]]] = []
        for entry in CONTROLLED_PRODUCT_CATALOG:
            aliases = [entry["productName"], *entry["aliases"]]
            q_tokens = [w for w in q_lower.split() if len(w) >= 3]
            exact_hit = any(
                q_lower in a.lower()
                or a.lower() in q_lower
                or (len(q_tokens) > 0 and all(w in a.lower() for w in q_tokens))
                for a in aliases
            )
            best_sim = max(_normalize_typo_similarity(q_lower, a) for a in aliases)
            if exact_hit or best_sim >= 0.78:
                scored_catalog.append((1.0 if exact_hit else best_sim, not exact_hit, entry))

        scored_catalog.sort(key=lambda item: item[0], reverse=True)
        for _score, is_typo_match, entry in scored_catalog:
            key = entry["productName"].lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            applicability = entry.get("applicability") or (
                "CONFIRMED APPLICABLE"
                if entry["verification"] == "verified_regulatory_mapping"
                else "POTENTIALLY APPLICABLE"
            )
            stds = [
                {
                    "standardCode": code,
                    "standardTitle": "",
                    "verification": entry["verification"],
                    "applicability": applicability,
                    "sourceUrl": "",
                }
                for code in entry["standards"]
            ] or (self._lookup_standards_for_term(entry["productName"]) if entry["verification"] != "requires_scope_confirmation" else [])
            suggestions.append({
                "id": f"cat-{re.sub(r'[^a-z0-9]+', '-', key).strip('-')}",
                "productName": entry["productName"],
                "category": entry["category"],
                "manufacturer": None,
                "countryOfOrigin": None,
                "description": entry["description"],
                "applicableStandards": stds,
                "certificationScheme": entry["scheme"],
                "source": "bis_category_mapping",
                "isVerified": entry["verification"] == "verified_regulatory_mapping",
                "didYouMean": entry["productName"] if is_typo_match else None,
                "fieldProvenance": {
                    "productName": "verified",
                    "category": "verified",
                    "description": "verified",
                    "manufacturer": "unverified",
                    "countryOfOrigin": "unverified",
                    "applicableStandards": entry["verification"] if stds else "unverified",
                    "certificationScheme": "verified" if "Requires" not in entry["scheme"] else "unverified",
                },
            })

        # Also check structured standard detector if still sparse
        if len(suggestions) < 3:
            det = detect_bis_standard_structured(clean_q)
            if det.is_supported and det.candidate:
                cand_name = det.candidate.standard_title.split("—")[0].strip()
                if cand_name.lower() not in seen_names:
                    seen_names.add(cand_name.lower())
                    suggestions.append({
                        "id": f"bis-{re.sub(r'[^a-z0-9]+', '-', det.candidate.standard_code.lower()).strip('-')}",
                        "productName": clean_q.title(),
                        "category": det.candidate.category,
                        "manufacturer": None,
                        "countryOfOrigin": None,
                        "description": det.candidate.scope_summary,
                        "applicableStandards": [{
                            "standardCode": det.candidate.standard_code,
                            "standardTitle": det.candidate.standard_title,
                            "verification": "verified_regulatory_evidence" if det.is_exact_match else "catalogue_metadata_only",
                            "sourceUrl": "",
                        }],
                        "certificationScheme": det.candidate.scheme,
                        "source": "bis_standard_metadata",
                        "isVerified": bool(det.is_exact_match),
                        "fieldProvenance": {
                            "productName": "user_query",
                            "category": "verified",
                            "description": "verified",
                            "manufacturer": "unverified",
                            "countryOfOrigin": "unverified",
                            "applicableStandards": "verified" if det.is_exact_match else "catalogue_metadata_only",
                            "certificationScheme": "verified",
                        },
                    })

        # Priority 4: Gemini supplementary classification only when needed (< 2 local matches)
        if allow_gemini and len(suggestions) < 2:
            ai_item = self._gemini_supplement(clean_q)
            if ai_item and ai_item["productName"].lower() not in seen_names:
                suggestions.append(ai_item)

        final = suggestions[:8]
        with self._lock:
            self._cache[cache_key] = (now, final)
        return final
