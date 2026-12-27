"""
ISense Stage 2.9: Automated Document Intelligence & Validation Engine.

Reuses existing pdfminer.six / clean_text / RegulatorySourceRegistry components
and adds lightweight OCR (pypdfium2 + pytesseract + Pillow), content-based
classification, structured field extraction, requirement matching, cross-document
consistency checks, and deterministic validation decisions.
"""

from __future__ import annotations

import io
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from rag.ingestion import clean_text, extract_text_from_docx

logger = logging.getLogger("isense_doc_intel")

RULE_VERSION = "2.9.1"
MIN_MANDATORY_FIELD_CONFIDENCE = 0.50

MANDATORY_FIELDS_BY_TYPE: Dict[str, List[str]] = {
    "Product Technical Data Sheet": ["productName", "manufacturer"],
    "Product Specification": ["productName", "manufacturer"],
    "Laboratory Test Report": ["laboratoryName", "reportNumber", "testStandard", "testResults"],
    "Manufacturer Incorporation Certificate": ["legalEntityName", "registrationNumber"],
    "Factory Licence": ["legalEntityName", "registrationNumber"],
    "GST Registration": ["legalEntityName", "gstin"],
    "Trademark Certificate": ["legalEntityName"],
    "Authorisation Letter": ["legalEntityName"],
    "Quality Management Certificate": ["legalEntityName"],
    "BIS Certificate or Licence": ["licenceNumber", "manufacturer", "standardNumber"],
}

# Canonical Stage 2.9 document types
DOCUMENT_TYPES: List[str] = [
    "Product Technical Data Sheet",
    "Product Specification",
    "Laboratory Test Report",
    "Manufacturer Incorporation Certificate",
    "Factory Licence",
    "GST Registration",
    "Trademark Certificate",
    "Authorisation Letter",
    "Quality Management Certificate",
    "BIS Certificate or Licence",
    "Other Supporting Document",
]

# Deterministic validation decision statuses
VALIDATION_STATUSES = {
    "PROCESSING",
    "VALIDATION_PASSED",
    "VALIDATION_PASSED_WITH_WARNINGS",
    "ACTION_REQUIRED",
    "REJECTED_AS_UNSUITABLE",
    "MANUAL_REVIEW_REQUIRED",
    "AUTHENTICITY_NOT_VERIFIED",
    "EXTRACTION_FAILED",
}

# Category aliases mapping UI/requirement category names -> canonical Stage 2.9 types
CATEGORY_TO_CANONICAL_TYPES: Dict[str, List[str]] = {
    "product specification": ["Product Technical Data Sheet", "Product Specification"],
    "product technical data sheet": ["Product Technical Data Sheet", "Product Specification"],
    "technical data sheet": ["Product Technical Data Sheet", "Product Specification"],
    "test report": ["Laboratory Test Report"],
    "laboratory test report": ["Laboratory Test Report"],
    "product test report": ["Laboratory Test Report"],
    "manufacturer certificate": [
        "Manufacturer Incorporation Certificate",
        "Factory Licence",
        "GST Registration",
        "Trademark Certificate",
        "Authorisation Letter",
        "BIS Certificate or Licence",
    ],
    "manufacturer incorporation & factory license": [
        "Manufacturer Incorporation Certificate",
        "Factory Licence",
    ],
    "manufacturer incorporation certificate": ["Manufacturer Incorporation Certificate"],
    "factory licence": ["Factory Licence"],
    "gst registration": ["GST Registration"],
    "trademark certificate": ["Trademark Certificate"],
    "authorisation letter": ["Authorisation Letter"],
    "quality manual": ["Quality Management Certificate"],
    "quality management certificate": ["Quality Management Certificate"],
    "legal mandate": [
        "BIS Certificate or Licence",
        "Authorisation Letter",
        "Manufacturer Incorporation Certificate",
    ],
    "bis certificate or licence": ["BIS Certificate or Licence"],
    "other supporting document": ["Other Supporting Document"],
}

# Weighted content signals for document classification (evaluated on extracted text, not filename alone)
_CLASSIFICATION_RULES: Dict[str, List[Tuple[str, float, str]]] = {
    "Product Technical Data Sheet": [
        (r"\b(data\s*sheet|technical\s*data\s*sheet|datasheet)\b", 0.35, "Datasheet header"),
        (r"\b(model\s*(?:no|number|name)|part\s*no|sku)\b", 0.20, "Model identifier"),
        (r"\b(electrical\s*ratings?|input\s*voltage|rated\s*power|frequency|wattage|ampere|v\s*ac|v\s*dc)\b", 0.25, "Electrical/technical rating"),
        (r"\b(dimensions|weight|operating\s*temperature|specifications?)\b", 0.15, "Technical specification block"),
        (r"\b(is\s*\d{3,5}|iec\s*\d{3,5})\b", 0.10, "Standard reference"),
    ],
    "Product Specification": [
        (r"\b(product\s*specification|technical\s*specification|spec\s*sheet)\b", 0.35, "Product specification title"),
        (r"\b(model|variant|series|architecture|material|construction)\b", 0.20, "Product design details"),
        (r"\b(voltage|watt|current|power|frequency|ip\d{2}|tolerance)\b", 0.25, "Technical parameter"),
        (r"\b(manufacturer|brand|oem)\b", 0.15, "Manufacturer reference"),
    ],
    "Laboratory Test Report": [
        (r"\b(test\s*report|laboratory\s*test\s*report|nabl|ilac|accredited\s*lab(?:oratory)?)\b", 0.38, "Test report / lab accreditation"),
        (r"\b(report\s*(?:no|number|id)|ulr\s*no|test\s*date|date\s*of\s*issue)\b", 0.24, "Report number/date"),
        (r"\b(clause|test\s*clause|pass|fail|complies|observation|measured\s*value|sample\s*received)\b", 0.25, "Clause-by-clause test results"),
        (r"\b(applicant|tested\s*for|test\s*standard|is\s*\d{3,5})\b", 0.15, "Applicant & test standard"),
    ],
    "Manufacturer Incorporation Certificate": [
        (r"\b(certificate\s*of\s*incorporation|corporate\s*identity\s*number|cin\b|ministry\s*of\s*corporate\s*affairs|registrar\s*of\s*companies)\b", 0.45, "Incorporation/MCA/CIN marker"),
        (r"\b(incorporated\s*(?:on|under)|companies\s*act|llp\s*identification|pan\b)\b", 0.30, "Companies Act / incorporation clause"),
        (r"\b(registered\s*office|private\s*limited|pvt\.?\s*ltd\.?|limited)\b", 0.20, "Corporate entity details"),
    ],
    "Factory Licence": [
        (r"\b(factory\s*licen[cs]e|licence\s*to\s*work\s*a\s*factory|chief\s*inspector\s*of\s*factories|factories\s*act)\b", 0.48, "Factory licence statutory header"),
        (r"\b(manufacturing\s*premises|installed\s*horsepower|maximum\s*workers|occupier|factory\s*registration)\b", 0.30, "Factory premises & registration details"),
        (r"\b(valid\s*(?:upto|until|till)|renewal|expiry\s*date)\b", 0.15, "Validity period"),
    ],
    "GST Registration": [
        (r"\b(goods\s*and\s*services\s*tax|gstin|form\s*gst\s*reg-06|registration\s*certificate\s*under\s*gst)\b", 0.45, "GST registration header"),
        (r"\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z\d]{1}Z[A-Z\d]{1}\b", 0.40, "15-char GSTIN pattern"),
        (r"\b(legal\s*name|trade\s*name|principal\s*place\s*of\s*business|date\s*of\s*liability)\b", 0.15, "GST entity metadata"),
    ],
    "Trademark Certificate": [
        (r"\b(trade\s*marks?\s*registry|certificate\s*of\s*registration\s*of\s*trade\s*mark|trade\s*marks\s*act)\b", 0.50, "Trademark registry header"),
        (r"\b(trademark\s*(?:no|number)|class\s*\d{1,2}|word\s*mark|device\s*mark|proprietor)\b", 0.35, "Trademark class & proprietor"),
    ],
    "Authorisation Letter": [
        (r"\b(authori[sz]ation\s*letter|letter\s*of\s*authori[sz]ation|hereby\s*authori[sz]e|authorized\s*indian\s*representative|air\b)\b", 0.45, "Authorisation grant clause"),
        (r"\b(on\s*behalf\s*of|signatory|power\s*of\s*attorney|undersigned|to\s*whom\s*it\s*may\s*concern)\b", 0.30, "Signatory / representation language"),
    ],
    "Quality Management Certificate": [
        (r"\b(iso\s*9001|quality\s*management\s*system|qms|quality\s*manual|iatf\s*16949)\b", 0.45, "QMS / ISO 9001 marker"),
        (r"\b(scope\s*of\s*certification|certification\s*body|surveillance|audit|internal\s*audit)\b", 0.30, "QMS certification scope"),
    ],
    "BIS Certificate or Licence": [
        (r"\b(bureau\s*of\s*indian\s*standards|bis\s*(?:licence|license|certificate|registration)|crs\s*registration|isi\s*mark)\b", 0.42, "BIS statutory authority marker"),
        (r"\b(cm/l[-\s]*\d+|r-\d{7,9}|grant\s*of\s*licence|compulsory\s*registration\s*scheme)\b", 0.38, "BIS CM/L or R-number pattern"),
        (r"\b(indian\s*standard|is\s*\d{3,5}|operative\s*(?:from|till)|validity)\b", 0.20, "Standard & validity"),
    ],
}

# Personal/unsuitable document content markers (resume, CV, academic marksheet)
_UNSUITABLE_PATTERNS: List[Tuple[str, str, str]] = [
    (
        r"\b(curriculum\s*vitae|resume|work\s*experience|professional\s*experience|career\s*objective|technical\s*skills|soft\s*skills|projects\s*undertaken|education\s*qualification|b\.?\s*tech|b\.?\s*e\.?|cgpa|gpa|linkedin\.com/in/|github\.com/)\b",
        "Personal Resume / CV",
        "Extracted content contains personal resume/CV sections (work experience, education, skills, or academic grades).",
    ),
    (
        r"\b(semester\s*marksheet|grade\s*card|statement\s*of\s*marks|academic\s*transcript|roll\s*number|sgpa|marks\s*obtained|university\s*examination)\b",
        "Academic Marksheet / Transcript",
        "Extracted content appears to be an academic marksheet or student transcript.",
    ),
]


def _normalize_whitespace(s: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _normalize_entity_name(s: Optional[str]) -> str:
    txt = (s or "").lower()
    txt = re.sub(r"\b(pvt\.?\s*ltd\.?|private\s*limited|ltd\.?|limited|inc\.?|llc|llp|co\.?)\b", "", txt)
    txt = re.sub(r"[^a-z0-9]+", " ", txt)
    return txt.strip()


def _normalize_std_code(s: Optional[str]) -> str:
    txt = (s or "").upper()
    m = re.search(r"IS\s*[-:]?\s*(\d{3,5})(?:\s*\(?\s*PART\s*[-:]?\s*(\d+)\s*\)?)?", txt)
    if m:
        return f"IS {m.group(1)}" + (f" (Part {m.group(2)})" if m.group(2) else "")
    return _normalize_whitespace(txt)


def _check_pdf_security(raw_bytes: bytes) -> List[str]:
    """Detect potentially active/malicious PDF constructs without executing them."""
    warnings: List[str] = []
    sample = raw_bytes[:512 * 1024]
    for marker, label in [
        (b"/JavaScript", "Embedded /JavaScript action"),
        (b"/JS", "Embedded /JS action"),
        (b"/Launch", "Embedded /Launch action"),
        (b"/OpenAction", "Embedded /OpenAction trigger"),
        (b"/EmbeddedFile", "Embedded file stream"),
    ]:
        if marker in sample:
            warnings.append(f"PDF security flag: {label} detected; active actions are not executed.")
    return warnings


def _detect_pdf_signature_presence(raw_bytes: bytes) -> Dict[str, Any]:
    """Inspect whether a PDF contains cryptographic signature dictionary markers (does NOT validate trust chain)."""
    has_sig = b"/ByteRange" in raw_bytes and b"/Sig" in raw_bytes
    return {
        "hasSignatureMarkers": has_sig,
        "status": "SIGNATURE_MARKERS_PRESENT_UNVERIFIED" if has_sig else "NO_DIGITAL_SIGNATURE",
        "note": (
            "PDF signature dictionary markers (/Sig, /ByteRange) detected, but certificate trust chain "
            "and revocation status are not independently verified."
            if has_sig
            else "No cryptographic PDF signature detected."
        ),
    }


def _ocr_pil_image(img: Any) -> Tuple[str, Optional[float], Optional[int], List[str]]:
    """Run Tesseract OCR on a PIL image with lightweight 90-degree orientation fallback."""
    notes: List[str] = []
    try:
        import pytesseract
    except ImportError:
        return "", None, None, ["OCR engine (pytesseract) is not installed."]

    best_text = ""
    best_conf: Optional[float] = None
    best_angle = 0

    def _run_once(pil_img: Any) -> Tuple[str, Optional[float]]:
        data = pytesseract.image_to_data(pil_img, output_type=pytesseract.Output.DICT)
        words: List[str] = []
        confs: List[float] = []
        for w, c in zip(data.get("text", []), data.get("conf", [])):
            w_str = (w or "").strip()
            try:
                c_val = float(c)
            except Exception:
                c_val = -1.0
            if w_str and c_val >= 0:
                words.append(w_str)
                confs.append(c_val)
        avg_conf = round(sum(confs) / len(confs), 1) if confs else None
        return clean_text(" ".join(words)), avg_conf

    try:
        best_text, best_conf = _run_once(img)
        # If initial orientation yields very little text or poor confidence, try 90/180/270
        if len(best_text) < 25 or (best_conf is not None and best_conf < 45.0):
            for angle in (90, 270, 180):
                rotated = img.rotate(angle, expand=True)
                t_rot, c_rot = _run_once(rotated)
                if len(t_rot) > len(best_text) + 15 or (
                    (c_rot or 0.0) > (best_conf or 0.0) + 10.0 and len(t_rot) >= 20
                ):
                    best_text = t_rot
                    best_conf = c_rot
                    best_angle = angle
            if best_angle != 0:
                notes.append(f"Detected rotated scan; applied {best_angle}° correction.")
        if best_conf is not None and best_conf < 55.0:
            notes.append(f"Low OCR confidence ({best_conf}%); scan quality may affect accuracy.")
        return best_text, best_conf, best_angle, notes
    except Exception as exc:
        logger.warning("OCR failed (%s)", type(exc).__name__)
        return "", None, None, [f"OCR execution failed ({type(exc).__name__})."]


def extract_document_content(
    file_path: str,
    original_filename: str,
    max_ocr_pages: int = 12,
) -> Dict[str, Any]:
    """
    Extract text and page-level diagnostics from PDF, image, DOCX, or text files.
    Never treats corrupt/empty files or failed OCR as valid empty documents.
    """
    if not file_path or not os.path.exists(file_path):
        return {
            "extractionStatus": "FAILED",
            "fullText": "",
            "pages": [],
            "pageCount": 0,
            "unreadablePages": [],
            "extractionLimitations": ["Uploaded file could not be located on storage."],
            "securityWarnings": [],
            "signatureInfo": {"hasSignatureMarkers": False, "status": "UNAVAILABLE"},
            "ocrUsed": False,
        }

    file_size = os.path.getsize(file_path)
    if file_size == 0:
        return {
            "extractionStatus": "FAILED",
            "fullText": "",
            "pages": [],
            "pageCount": 0,
            "unreadablePages": [],
            "extractionLimitations": ["File is empty (0 bytes)."],
            "securityWarnings": [],
            "signatureInfo": {"hasSignatureMarkers": False, "status": "UNAVAILABLE"},
            "ocrUsed": False,
        }

    ext = os.path.splitext(original_filename or file_path)[1].lower()

    # Image extraction via Pillow + Tesseract
    if ext in {".png", ".jpg", ".jpeg", ".webp"}:
        try:
            from PIL import Image, ImageOps
            with Image.open(file_path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                text, conf, angle, notes = _ocr_pil_image(im)
            if not text:
                return {
                    "extractionStatus": "FAILED",
                    "fullText": "",
                    "pages": [{"pageNumber": 1, "text": "", "method": "ocr_failed", "unreadable": True, "ocrConfidence": conf, "warnings": notes or ["No readable text detected in image."]}],
                    "pageCount": 1,
                    "unreadablePages": [1],
                    "extractionLimitations": notes or ["Image OCR yielded no readable text."],
                    "securityWarnings": [],
                    "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
                    "ocrUsed": True,
                }
            return {
                "extractionStatus": "PARTIAL" if (conf is not None and conf < 55.0) else "SUCCESS",
                "fullText": text,
                "pages": [{"pageNumber": 1, "text": text, "method": "ocr", "unreadable": False, "ocrConfidence": conf, "rotationApplied": angle, "warnings": notes}],
                "pageCount": 1,
                "unreadablePages": [],
                "extractionLimitations": notes,
                "securityWarnings": [],
                "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
                "ocrUsed": True,
            }
        except Exception as exc:
            return {
                "extractionStatus": "FAILED",
                "fullText": "",
                "pages": [],
                "pageCount": 0,
                "unreadablePages": [1],
                "extractionLimitations": [f"Corrupt or unreadable image ({type(exc).__name__})."],
                "securityWarnings": [],
                "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
                "ocrUsed": False,
            }

    # DOCX extraction
    if ext in {".docx"}:
        text = extract_text_from_docx(file_path)
        if not text:
            return {
                "extractionStatus": "FAILED",
                "fullText": "",
                "pages": [],
                "pageCount": 0,
                "unreadablePages": [1],
                "extractionLimitations": ["DOCX file is corrupt or contains no extractable text."],
                "securityWarnings": [],
                "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
                "ocrUsed": False,
            }
        return {
            "extractionStatus": "SUCCESS",
            "fullText": text,
            "pages": [{"pageNumber": 1, "text": text, "method": "docx_xml", "unreadable": False, "warnings": []}],
            "pageCount": 1,
            "unreadablePages": [],
            "extractionLimitations": [],
            "securityWarnings": [],
            "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
            "ocrUsed": False,
        }

    # Plain text / markdown / csv fallback for tests or supporting text files
    if ext in {".txt", ".md", ".csv"}:
        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                text = clean_text(f.read())
            return {
                "extractionStatus": "SUCCESS" if text else "FAILED",
                "fullText": text,
                "pages": [{"pageNumber": 1, "text": text, "method": "plain_text", "unreadable": not bool(text), "warnings": []}],
                "pageCount": 1,
                "unreadablePages": [] if text else [1],
                "extractionLimitations": [] if text else ["Text file is empty."],
                "securityWarnings": [],
                "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
                "ocrUsed": False,
            }
        except Exception as exc:
            return {
                "extractionStatus": "FAILED",
                "fullText": "",
                "pages": [],
                "pageCount": 0,
                "unreadablePages": [1],
                "extractionLimitations": [f"Text read failed ({type(exc).__name__})."],
                "securityWarnings": [],
                "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
                "ocrUsed": False,
            }

    # PDF extraction (text layer first via pdfminer/pypdf, OCR fallback via pypdfium2 + pytesseract)
    if ext != ".pdf":
        return {
            "extractionStatus": "PARTIAL",
            "fullText": "",
            "pages": [],
            "pageCount": 0,
            "unreadablePages": [],
            "extractionLimitations": [f"Automated text extraction is not supported for '{ext}' files; manual review required."],
            "securityWarnings": [],
            "signatureInfo": {"hasSignatureMarkers": False, "status": "NOT_APPLICABLE"},
            "ocrUsed": False,
        }

    with open(file_path, "rb") as f:
        raw_bytes = f.read()

    if not raw_bytes.lstrip().startswith(b"%PDF-"):
        return {
            "extractionStatus": "FAILED",
            "fullText": "",
            "pages": [],
            "pageCount": 0,
            "unreadablePages": [],
            "extractionLimitations": ["Invalid PDF signature: file does not start with %PDF-."],
            "securityWarnings": [],
            "signatureInfo": {"hasSignatureMarkers": False, "status": "UNAVAILABLE"},
            "ocrUsed": False,
        }

    security_warnings = _check_pdf_security(raw_bytes)
    signature_info = _detect_pdf_signature_presence(raw_bytes)

    # Validate PDF structure and page count with pypdf
    page_count = 0
    pypdf_texts: Dict[int, str] = {}
    page_rotations: Dict[int, int] = {}
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return {
                    "extractionStatus": "FAILED",
                    "fullText": "",
                    "pages": [],
                    "pageCount": 0,
                    "unreadablePages": [],
                    "extractionLimitations": ["PDF is password-protected / encrypted and cannot be extracted."],
                    "securityWarnings": security_warnings,
                    "signatureInfo": signature_info,
                    "ocrUsed": False,
                }
        page_count = len(reader.pages)
        for idx, page in enumerate(reader.pages, start=1):
            page_rotations[idx] = int(page.get("/Rotate", 0) or 0)
            try:
                pypdf_texts[idx] = clean_text(page.extract_text() or "")
            except Exception:
                pypdf_texts[idx] = ""
    except Exception as exc:
        return {
            "extractionStatus": "FAILED",
            "fullText": "",
            "pages": [],
            "pageCount": 0,
            "unreadablePages": [],
            "extractionLimitations": [f"Corrupt or malformed PDF structure ({type(exc).__name__})."],
            "securityWarnings": security_warnings,
            "signatureInfo": signature_info,
            "ocrUsed": False,
        }

    if page_count == 0:
        return {
            "extractionStatus": "FAILED",
            "fullText": "",
            "pages": [],
            "pageCount": 0,
            "unreadablePages": [],
            "extractionLimitations": ["PDF contains 0 pages."],
            "securityWarnings": security_warnings,
            "signatureInfo": signature_info,
            "ocrUsed": False,
        }

    # Also try pdfminer.six for higher-fidelity layout text extraction
    pdfminer_texts: Dict[int, str] = {}
    try:
        from pdfminer.high_level import extract_pages
        from pdfminer.layout import LTTextContainer
        for idx, page_layout in enumerate(extract_pages(file_path), start=1):
            buf = []
            for element in page_layout:
                if isinstance(element, LTTextContainer):
                    buf.append(element.get_text())
            pdfminer_texts[idx] = clean_text("\n".join(buf))
    except Exception:
        # pypdf already parsed the pages; continue and fall back to OCR if needed
        pass

    pages: List[Dict[str, Any]] = []
    unreadable_pages: List[int] = []
    limitations: List[str] = []
    ocr_used = False
    ocr_pages_run = 0

    pdfium_doc = None
    for pno in range(1, page_count + 1):
        txt = pdfminer_texts.get(pno) or pypdf_texts.get(pno) or ""
        if len(pypdf_texts.get(pno, "")) > len(txt):
            txt = pypdf_texts[pno]

        if len(txt) >= 25:
            pages.append({
                "pageNumber": pno,
                "text": txt,
                "method": "pdf_text",
                "unreadable": False,
                "rotationMetadata": page_rotations.get(pno, 0),
                "warnings": [],
            })
            continue

        # Scanned or image-only page -> attempt OCR with pypdfium2 + pytesseract
        if ocr_pages_run >= max_ocr_pages:
            unreadable_pages.append(pno)
            limitations.append(f"Page {pno}: OCR skipped (exceeded {max_ocr_pages}-page OCR limit).")
            pages.append({
                "pageNumber": pno,
                "text": txt,
                "method": "ocr_skipped",
                "unreadable": True,
                "warnings": ["Exceeded per-document OCR page cap."],
            })
            continue

        try:
            import pypdfium2 as pdfium
            if pdfium_doc is None:
                pdfium_doc = pdfium.PdfDocument(raw_bytes)
            bitmap = pdfium_doc[pno - 1].render(scale=2.0)
            pil_img = bitmap.to_pil()
            ocr_used = True
            ocr_pages_run += 1
            ocr_text, ocr_conf, angle, ocr_notes = _ocr_pil_image(pil_img)
            if ocr_text:
                pages.append({
                    "pageNumber": pno,
                    "text": ocr_text,
                    "method": "ocr",
                    "unreadable": False,
                    "ocrConfidence": ocr_conf,
                    "rotationApplied": angle,
                    "warnings": ocr_notes,
                })
                limitations.extend([f"Page {pno}: {n}" for n in ocr_notes])
            else:
                unreadable_pages.append(pno)
                msg = ocr_notes[0] if ocr_notes else "Scanned page yielded no readable text."
                limitations.append(f"Page {pno}: {msg}")
                pages.append({
                    "pageNumber": pno,
                    "text": "",
                    "method": "ocr_failed",
                    "unreadable": True,
                    "ocrConfidence": ocr_conf,
                    "warnings": [msg],
                })
        except Exception as exc:
            unreadable_pages.append(pno)
            msg = f"Scanned page OCR unavailable ({type(exc).__name__})."
            limitations.append(f"Page {pno}: {msg}")
            pages.append({
                "pageNumber": pno,
                "text": "",
                "method": "ocr_failed",
                "unreadable": True,
                "warnings": [msg],
            })

    if pdfium_doc is not None:
        try:
            pdfium_doc.close()
        except Exception:
            pass

    full_text = "\n\n".join(p["text"] for p in pages if p.get("text"))
    if not full_text:
        status = "FAILED"
    elif unreadable_pages:
        status = "PARTIAL"
    else:
        status = "SUCCESS"

    return {
        "extractionStatus": status,
        "fullText": full_text,
        "pages": pages,
        "pageCount": page_count,
        "unreadablePages": unreadable_pages,
        "extractionLimitations": list(dict.fromkeys(limitations)),
        "securityWarnings": security_warnings,
        "signatureInfo": signature_info,
        "ocrUsed": ocr_used,
    }


def classify_document(
    extracted_text: str,
    filename: str = "",
    selected_category: str = "",
) -> Dict[str, Any]:
    """
    Classify document from extracted content (not filename/selected category alone).
    Flags obvious personal/unsuitable uploads (e.g. resume uploaded as technical datasheet).
    Never forces uncertain documents into a category.
    """
    text = (extracted_text or "").strip()
    fname_lower = (filename or "").lower()
    sel_lower = (selected_category or "").strip().lower()

    warnings: List[str] = []
    unsuitable_type: Optional[str] = None
    unsuitable_reason: Optional[str] = None
    supporting_evidence: List[Dict[str, Any]] = []

    # 1. Check content for obvious unsuitable personal/academic documents
    for pattern, label, reason in _UNSUITABLE_PATTERNS:
        matches = list(re.finditer(pattern, text, flags=re.IGNORECASE))
        if len(matches) >= 2:
            unsuitable_type = label
            unsuitable_reason = reason
            for m in matches[:4]:
                start = max(0, m.start() - 25)
                end = min(len(text), m.end() + 25)
                supporting_evidence.append({
                    "signal": label,
                    "snippet": _normalize_whitespace(text[start:end]),
                })
            break

    # Also check filename if text is sparse or as supporting signal
    if not unsuitable_type and re.search(
        r"(?:^|[^a-z0-9])(resume|cv|curriculum[_ -]?vitae|biodata|marksheet|transcript)(?:[^a-z0-9]|$)",
        fname_lower,
    ):
        unsuitable_type = "Personal Resume / Academic Document"
        unsuitable_reason = f"Filename '{filename}' indicates a personal resume or academic record rather than a BIS compliance document."

    if unsuitable_type:
        warnings.append(
            f"Category mismatch: uploaded file appears to be a {unsuitable_type}, not a '{selected_category or 'regulatory document'}'."
        )
        return {
            "predictedType": "Other Supporting Document",
            "detectedSubType": unsuitable_type,
            "confidence": 0.92,
            "supportingEvidence": supporting_evidence,
            "alternativeClassifications": [],
            "warnings": warnings,
            "isUnsuitable": True,
            "unsuitableReason": unsuitable_reason,
            "selectedCategory": selected_category,
            "categoryMatchesSelection": False,
        }

    # 2. Score each canonical document type from extracted content
    scores: Dict[str, float] = {dt: 0.0 for dt in DOCUMENT_TYPES}
    ev_by_type: Dict[str, List[Dict[str, Any]]] = {dt: [] for dt in DOCUMENT_TYPES}

    for doc_type, rules in _CLASSIFICATION_RULES.items():
        total = 0.0
        for pattern, weight, label in rules:
            m = re.search(pattern, text, flags=re.IGNORECASE)
            if m:
                total += weight
                start = max(0, m.start() - 25)
                end = min(len(text), m.end() + 25)
                ev_by_type[doc_type].append({
                    "signal": label,
                    "snippet": _normalize_whitespace(text[start:end]),
                })
        scores[doc_type] = min(round(total, 3), 0.98)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_type, top_score = ranked[0]
    alternatives = [
        {"type": t, "confidence": s}
        for t, s in ranked[1:4]
        if s >= 0.20
    ]

    # Do not force uncertain documents into a specific category
    if top_score < 0.35 or len(text) < 20:
        predicted = "Other Supporting Document"
        confidence = round(top_score, 3) if len(text) >= 20 else 0.0
        warnings.append(
            "Document type could not be determined with sufficient confidence from extracted text; manual review required."
        )
    else:
        predicted = top_type
        confidence = round(top_score, 3)

    expected_types = CATEGORY_TO_CANONICAL_TYPES.get(sel_lower, [])
    category_matches = (
        True
        if (not expected_types or predicted == "Other Supporting Document")
        else (predicted in expected_types or any(a["type"] in expected_types and a["confidence"] >= 0.40 for a in alternatives))
    )
    if expected_types and not category_matches and predicted != "Other Supporting Document":
        warnings.append(
            f"Content classification '{predicted}' ({int(confidence * 100)}%) does not match selected category '{selected_category}'."
        )

    return {
        "predictedType": predicted,
        "detectedSubType": None,
        "confidence": confidence,
        "supportingEvidence": ev_by_type.get(predicted, [])[:5],
        "alternativeClassifications": alternatives,
        "warnings": warnings,
        "isUnsuitable": False,
        "unsuitableReason": None,
        "selectedCategory": selected_category,
        "categoryMatchesSelection": category_matches,
    }


def _find_field_in_pages(
    pages: List[Dict[str, Any]],
    patterns: List[str],
    confidence: float = 0.85,
) -> Dict[str, Any]:
    """Search extracted pages for the first matching field value without fabricating."""
    for p in pages:
        pno = p.get("pageNumber", 1)
        ptext = p.get("text") or ""
        if not ptext:
            continue
        for pat in patterns:
            m = re.search(pat, ptext, flags=re.IGNORECASE | re.MULTILINE)
            if m:
                val = _normalize_whitespace(m.group(1) if m.lastindex else m.group(0))
                if val and len(val) >= 2:
                    start = max(0, m.start() - 20)
                    end = min(len(ptext), m.end() + 20)
                    return {
                        "value": val[:200],
                        "sourcePage": pno,
                        "supportingText": _normalize_whitespace(ptext[start:end]),
                        "boundingLocation": None,
                        "confidence": confidence,
                        "validationStatus": "EXTRACTED",
                    }
    return {
        "value": None,
        "sourcePage": None,
        "supportingText": None,
        "boundingLocation": None,
        "confidence": 0.0,
        "validationStatus": "MISSING",
    }


def extract_structured_fields(
    doc_type: str,
    pages: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """
    Extract type-specific structured fields with page provenance and confidence.
    Never fabricates missing fields.
    """
    if not pages:
        return {}

    if doc_type in {"Product Technical Data Sheet", "Product Specification"}:
        return {
            "productName": _find_field_in_pages(pages, [r"(?:product\s*name|item\s*name|equipment|device)\s*[:\-]\s*([^\n\r;]{2,100})"]),
            "manufacturer": _find_field_in_pages(pages, [r"(?:manufacturer|brand|made\s*by|oem)\s*[:\-]\s*([^\n\r;]{2,100})"]),
            "modelNumber": _find_field_in_pages(pages, [r"(?:model\s*(?:no\.?|number|name|designation)?|part\s*no\.?)\s*[:\-]\s*([A-Za-z0-9\-_/\.]{2,50})"]),
            "productCategory": _find_field_in_pages(pages, [r"(?:product\s*category|category|classification)\s*[:\-]\s*([^\n\r;]{2,80})"], 0.78),
            "technicalSpecifications": _find_field_in_pages(pages, [r"(?:technical\s*specifications?|specifications?)\s*[:\-]\s*([^\n\r]{5,180})"], 0.75),
            "electricalRatings": _find_field_in_pages(pages, [r"(?:electrical\s*ratings?|rated\s*(?:voltage|power|input)|input)\s*[:\-]\s*([^\n\r;]{3,100})", r"\b(\d{2,3}\s*(?:-\s*\d{2,3}\s*)?V\s*(?:AC|DC)?(?:\s*,\s*\d+(?:\.\d+)?\s*(?:A|W|Hz))?)\b"]),
            "referencedStandards": _find_field_in_pages(pages, [r"\b((?:IS|IEC)\s*\d{3,5}(?:\s*\(Part\s*\d+\))?(?:\s*:\s*\d{4})?)\b"], 0.88),
            "documentVersion": _find_field_in_pages(pages, [r"(?:version|rev(?:ision)?)\s*[:\-]\s*([A-Za-z0-9\.\-]{1,20})"], 0.75),
            "documentDate": _find_field_in_pages(pages, [r"(?:date|issued\s*on|effective\s*date)\s*[:\-]\s*(\d{1,4}[-/]\d{1,2}[-/]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4})"], 0.78),
        }

    if doc_type == "Laboratory Test Report":
        return {
            "laboratoryName": _find_field_in_pages(pages, [r"(?:laboratory\s*name|testing\s*laboratory|lab\s*name|tested\s*by)\s*[:\-]\s*([^\n\r;]{3,120})"]),
            "reportNumber": _find_field_in_pages(pages, [r"(?:report\s*(?:no\.?|number|id)|ulr\s*(?:no\.?)?)\s*[:\-]\s*([A-Za-z0-9\-_/\.]{4,60})"]),
            "applicantManufacturer": _find_field_in_pages(pages, [r"(?:applicant|manufacturer|client|customer)\s*[:\-]\s*([^\n\r;]{2,120})"]),
            "productDescription": _find_field_in_pages(pages, [r"(?:product\s*description|sample\s*description|eut|product\s*name)\s*[:\-]\s*([^\n\r;]{3,140})"]),
            "modelNumber": _find_field_in_pages(pages, [r"(?:model\s*(?:no\.?|number)?)\s*[:\-]\s*([A-Za-z0-9\-_/\.]{2,50})"]),
            "testStandard": _find_field_in_pages(pages, [r"(?:test\s*standard|standard\s*applied|as\s*per)\s*[:\-]\s*((?:IS|IEC)\s*\d{3,5}[^\n\r;]{0,40})", r"\b((?:IS|IEC)\s*\d{3,5}(?:\s*\(Part\s*\d+\))?)\b"]),
            "testDate": _find_field_in_pages(pages, [r"(?:test\s*date|date\s*of\s*test(?:ing)?)\s*[:\-]\s*(\d{1,4}[-/]\d{1,2}[-/]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4})"]),
            "testResults": _find_field_in_pages(pages, [r"(?:overall\s*result|test\s*results?|verdict|conclusion)\s*[:\-]\s*(PASS|FAIL|COMPLIES|DOES\s*NOT\s*COMPLY|[^\n\r;]{3,80})"]),
            "reportIssueDate": _find_field_in_pages(pages, [r"(?:issue\s*date|date\s*of\s*issue|report\s*date)\s*[:\-]\s*(\d{1,4}[-/]\d{1,2}[-/]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4})"]),
        }

    if doc_type == "BIS Certificate or Licence":
        return {
            "licenceNumber": _find_field_in_pages(pages, [r"\b((?:CM/L|R)[-\s]*\d{5,10})\b", r"(?:licence\s*no\.?|cm/l\s*no\.?|registration\s*no\.?)\s*[:\-]\s*([A-Za-z0-9\-/]{4,40})"]),
            "manufacturer": _find_field_in_pages(pages, [r"(?:manufacturer|licensee|granted\s*to)\s*[:\-]\s*([^\n\r;]{2,120})"]),
            "product": _find_field_in_pages(pages, [r"(?:product|article|item)\s*[:\-]\s*([^\n\r;]{2,120})"]),
            "standardNumber": _find_field_in_pages(pages, [r"\b(IS\s*\d{3,5}(?:\s*\(Part\s*\d+\))?(?:\s*:\s*\d{4})?)\b"]),
            "licenceStatus": _find_field_in_pages(pages, [r"(?:licence\s*status|status)\s*[:\-]\s*(operative|active|expired|cancelled|suspended|valid)"], 0.80),
            "validityInfo": _find_field_in_pages(pages, [r"(?:valid\s*(?:upto|until|till)|validity|expiry\s*date)\s*[:\-]\s*([^\n\r;]{4,60})"]),
        }

    # Manufacturer / legal documents
    return {
        "legalEntityName": _find_field_in_pages(pages, [r"(?:legal\s*name|entity\s*name|company\s*name|name\s*of\s*(?:company|factory|applicant)|registered\s*name)\s*[:\-]\s*([^\n\r;]{2,120})"]),
        "registrationNumber": _find_field_in_pages(pages, [r"(?:registration\s*(?:no\.?|number)|cin|licence\s*(?:no\.?|number)|certificate\s*(?:no\.?|number))\s*[:\-]\s*([A-Za-z0-9\-_/]{4,50})"]),
        "gstin": _find_field_in_pages(pages, [r"\b(\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z\d]{1}Z[A-Z\d]{1})\b"], 0.92),
        "registeredAddress": _find_field_in_pages(pages, [r"(?:registered\s*(?:office|address)|address|principal\s*place\s*of\s*business)\s*[:\-]\s*([^\n\r]{8,180})"], 0.75),
        "issueDate": _find_field_in_pages(pages, [r"(?:issue\s*date|date\s*of\s*(?:issue|incorporation|registration))\s*[:\-]\s*(\d{1,4}[-/]\d{1,2}[-/]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4})"]),
        "expiryDate": _find_field_in_pages(pages, [r"(?:expiry\s*date|valid\s*(?:upto|until|till))\s*[:\-]\s*(\d{1,4}[-/]\d{1,2}[-/]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4})"]),
    }


def _parse_date_flexible(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    s = _normalize_whitespace(val)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def match_document_to_requirement(
    doc: Dict[str, Any],
    app: Dict[str, Any],
    requirement: Optional[Dict[str, Any]],
    classification: Dict[str, Any],
    extracted_fields: Dict[str, Dict[str, Any]],
    full_text: str,
    user_corrected_fields: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Compare document against application product, manufacturer, model, BIS standard,
    and target requirement. Produces traceable Document -> Application -> Requirement mapping.
    Mandatory missing or low-confidence fields block automatic matching.
    User-corrected values are explicitly tagged and never treated as independently verified.
    """
    mismatches: List[str] = []
    matched_criteria: List[str] = []
    supporting_evidence: List[str] = []
    source_pages: List[int] = []
    used_user_corrected = False
    corrected_map = user_corrected_fields or {}

    def _effective_field(keys: List[str]) -> Tuple[Optional[str], bool, float, Optional[int]]:
        for k in keys:
            if k in corrected_map and str(corrected_map[k]).strip():
                orig_page = (extracted_fields.get(k) or {}).get("sourcePage")
                return str(corrected_map[k]).strip(), True, 0.5, orig_page
            f = extracted_fields.get(k) or {}
            if f.get("value"):
                return str(f["value"]), False, float(f.get("confidence") or 0.0), f.get("sourcePage")
        return None, False, 0.0, None

    if classification.get("isUnsuitable"):
        return {
            "documentId": doc.get("id"),
            "applicationId": app.get("id"),
            "requirementId": requirement.get("id") if requirement else None,
            "requirementTitle": requirement.get("title") if requirement else None,
            "isMatch": False,
            "matchScore": 0.0,
            "usedUserCorrectedValues": False,
            "matchedCriteria": [],
            "mismatches": [classification.get("unsuitableReason") or "Document is unsuitable for BIS compliance."],
            "supportingEvidence": [e.get("snippet", "") for e in classification.get("supportingEvidence", [])],
            "sourcePages": [],
        }

    # Check requirement document-type alignment (category match alone is never sufficient proof)
    predicted_type = classification.get("predictedType")
    req_title = (requirement.get("title") if requirement else doc.get("category") or "").strip().lower()
    expected_types: List[str] = []
    for k, v in CATEGORY_TO_CANONICAL_TYPES.items():
        if k in req_title or req_title in k:
            expected_types.extend(v)
    if expected_types and predicted_type not in expected_types and predicted_type != "Other Supporting Document":
        mismatches.append(
            f"Document type '{predicted_type}' does not match requirement '{requirement.get('title') if requirement else doc.get('category')}'."
        )
    elif expected_types and predicted_type in expected_types:
        matched_criteria.append(f"Document type '{predicted_type}' aligns with requirement.")

    # Mandatory field completeness & confidence check
    mandatory_keys = MANDATORY_FIELDS_BY_TYPE.get(predicted_type, [])
    for mk in mandatory_keys:
        if mk in corrected_map and str(corrected_map[mk]).strip():
            used_user_corrected = True
            matched_criteria.append(f"Mandatory field '{mk}' supplied via USER_CORRECTED metadata (not independently verified).")
            continue
        f_obj = extracted_fields.get(mk) or {}
        if not f_obj.get("value"):
            mismatches.append(f"Mandatory field '{mk}' is missing from extracted document content.")
        elif float(f_obj.get("confidence") or 0.0) < MIN_MANDATORY_FIELD_CONFIDENCE:
            mismatches.append(
                f"Mandatory field '{mk}' has low extraction confidence ({f_obj.get('confidence')}); cannot pass automatically."
            )

    # Manufacturer identity check
    app_mfg = _normalize_entity_name(app.get("manufacturer"))
    doc_mfg_val, mfg_corr, _, mfg_pg = _effective_field(["manufacturer", "applicantManufacturer", "legalEntityName"])
    if mfg_pg:
        source_pages.append(mfg_pg)
    if app_mfg and doc_mfg_val:
        doc_mfg = _normalize_entity_name(doc_mfg_val)
        tag = " [USER_CORRECTED]" if mfg_corr else ""
        if mfg_corr:
            used_user_corrected = True
        if app_mfg == doc_mfg or app_mfg in doc_mfg or doc_mfg in app_mfg:
            matched_criteria.append(f"Manufacturer matches ('{doc_mfg_val}'{tag}).")
            supporting_evidence.append(f"Manufacturer: {doc_mfg_val}{tag}")
        else:
            mismatches.append(
                f"Manufacturer mismatch: application specifies '{app.get('manufacturer')}', document states '{doc_mfg_val}'."
            )

    # Product / Model check
    app_prod = _normalize_whitespace(app.get("productName")).lower()
    doc_prod_val, prod_corr, _, prod_pg = _effective_field(["productName", "productDescription", "product"])
    if prod_pg:
        source_pages.append(prod_pg)
    if app_prod and doc_prod_val:
        tag = " [USER_CORRECTED]" if prod_corr else ""
        if prod_corr:
            used_user_corrected = True
        if app_prod in doc_prod_val.lower() or doc_prod_val.lower() in app_prod:
            matched_criteria.append(f"Product matches ('{doc_prod_val}'{tag}).")
        elif predicted_type in {"Product Technical Data Sheet", "Product Specification", "Laboratory Test Report", "BIS Certificate or Licence"}:
            mismatches.append(
                f"Product mismatch: application is for '{app.get('productName')}', document describes '{doc_prod_val}'."
            )

    app_model = _normalize_whitespace(app.get("modelNumber")).lower()
    doc_model_val, mod_corr, _, mod_pg = _effective_field(["modelNumber"])
    if mod_pg:
        source_pages.append(mod_pg)
    if app_model and doc_model_val:
        tag = " [USER_CORRECTED]" if mod_corr else ""
        if mod_corr:
            used_user_corrected = True
        if app_model == doc_model_val.lower():
            matched_criteria.append(f"Model number matches ('{doc_model_val}'{tag}).")
        else:
            mismatches.append(
                f"Model mismatch: application specifies '{app.get('modelNumber')}', document states '{doc_model_val}'."
            )
    elif app_model and predicted_type in {"Product Technical Data Sheet", "Product Specification", "Laboratory Test Report"} and not doc_model_val:
        mismatches.append(f"Model number '{app.get('modelNumber')}' is required by application but missing in document.")

    # Standard alignment check
    app_stds = [_normalize_std_code(s) for s in (app.get("standards") or []) if s]
    if not app_stds and app.get("standardCode") and app.get("standardCode") != "Under Determination":
        app_stds = [_normalize_std_code(app.get("standardCode"))]
    doc_std_val, std_corr, _, std_pg = _effective_field(["referencedStandards", "testStandard", "standardNumber"])
    if std_pg:
        source_pages.append(std_pg)
    if app_stds and doc_std_val:
        norm_doc_std = _normalize_std_code(doc_std_val)
        tag = " [USER_CORRECTED]" if std_corr else ""
        if std_corr:
            used_user_corrected = True
        if any(norm_doc_std == s or norm_doc_std in s or s in norm_doc_std for s in app_stds):
            matched_criteria.append(f"Standard '{norm_doc_std}' aligns with application standards{tag}.")
        elif predicted_type in {"Laboratory Test Report", "BIS Certificate or Licence"}:
            mismatches.append(
                f"Standard mismatch: application targets {', '.join(app_stds)}, document references '{norm_doc_std}'."
            )

    # Expiry check
    expiry_val, _, _, exp_pg = _effective_field(["expiryDate", "validityInfo"])
    if exp_pg:
        source_pages.append(exp_pg)
    exp_dt = _parse_date_flexible(expiry_val)
    if exp_dt and exp_dt < datetime.now(timezone.utc):
        mismatches.append(f"Document appears expired as of {expiry_val}.")

    # Category match alone is never sufficient proof
    non_category_criteria = [c for c in matched_criteria if not c.startswith("Document type ")]
    total_checks = len(matched_criteria) + len(mismatches)
    score = round(len(matched_criteria) / total_checks, 3) if total_checks > 0 else 0.0
    is_match = len(mismatches) == 0 and len(non_category_criteria) > 0

    return {
        "documentId": doc.get("id"),
        "applicationId": app.get("id"),
        "requirementId": requirement.get("id") if requirement else None,
        "requirementTitle": requirement.get("title") if requirement else None,
        "isMatch": is_match,
        "matchScore": score,
        "usedUserCorrectedValues": used_user_corrected,
        "matchedCriteria": matched_criteria,
        "mismatches": mismatches,
        "supportingEvidence": supporting_evidence,
        "sourcePages": sorted(set(source_pages)),
    }


def check_cross_document_consistency(app_docs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Compare extracted fields across active documents in the same application.
    Distinguishes EXACT_MATCH, MINOR_FORMAT_DIFFERENCE, MATERIAL_CONFLICT, MISSING_INFORMATION, POSSIBLE_DUPLICATE.
    """
    active = [d for d in app_docs if d.get("status") != "Replaced"]
    findings: List[Dict[str, Any]] = []

    # 1. Duplicate hash detection across requirements/categories
    by_hash: Dict[str, List[Dict[str, Any]]] = {}
    for d in active:
        h = d.get("sha256")
        if h:
            by_hash.setdefault(h, []).append(d)
    for h, group in by_hash.items():
        if len(group) > 1:
            findings.append({
                "field": "fileContent",
                "status": "POSSIBLE_DUPLICATE",
                "severity": "warning",
                "documentIds": [g["id"] for g in group],
                "message": f"Identical file content (SHA-256) uploaded across {len(group)} documents: {', '.join(g.get('fileName', g['id']) for g in group)}.",
            })

    # 2. Field-level comparison across documents with intelligence payloads
    def _compare_field(field_label: str, keys: List[str], normalizer=_normalize_entity_name):
        raw_vals: List[Tuple[str, str]] = []
        for d in active:
            intel = d.get("intelligence") or {}
            fields = intel.get("extractedFields") or {}
            for k in keys:
                val = (fields.get(k) or {}).get("value")
                if val:
                    raw_vals.append((d["id"], str(val)))
                    break
        if len(raw_vals) < 2:
            return
        distinct_raw = {v.strip() for _, v in raw_vals}
        distinct_norm = {normalizer(v) for _, v in raw_vals if normalizer(v)}
        if len(distinct_raw) == 1:
            findings.append({
                "field": field_label,
                "status": "EXACT_MATCH",
                "severity": "info",
                "documentIds": [doc_id for doc_id, _ in raw_vals],
                "message": f"{field_label} matches across {len(raw_vals)} documents ({next(iter(distinct_raw))}).",
            })
        elif len(distinct_norm) <= 1:
            findings.append({
                "field": field_label,
                "status": "MINOR_FORMAT_DIFFERENCE",
                "severity": "info",
                "documentIds": [doc_id for doc_id, _ in raw_vals],
                "message": f"{field_label} has minor formatting differences: {', '.join(sorted(distinct_raw))}.",
            })
        else:
            findings.append({
                "field": field_label,
                "status": "MATERIAL_CONFLICT",
                "severity": "error",
                "documentIds": [doc_id for doc_id, _ in raw_vals],
                "message": f"Material conflict in {field_label} across documents: {', '.join(sorted(distinct_raw))}.",
            })

    _compare_field("manufacturerName", ["manufacturer", "applicantManufacturer", "legalEntityName"], _normalize_entity_name)
    _compare_field("modelNumber", ["modelNumber"], lambda s: _normalize_whitespace(s).lower())
    _compare_field("standardNumber", ["referencedStandards", "testStandard", "standardNumber"], _normalize_std_code)
    _compare_field("certificateNumber", ["licenceNumber", "reportNumber", "registrationNumber"], lambda s: _normalize_whitespace(s).upper())

    has_conflict = any(f["status"] == "MATERIAL_CONFLICT" for f in findings)
    return {
        "hasMaterialConflict": has_conflict,
        "findings": findings,
    }


def validate_regulatory_alignment(
    app: Dict[str, Any],
    extracted_fields: Dict[str, Dict[str, Any]],
    source_registry: Any,
) -> Dict[str, Any]:
    """
    Validate claimed standards against RegulatorySourceRegistry.
    Returns REGULATORY_VERIFICATION_UNAVAILABLE when official evidence is absent.
    """
    claimed_stds: List[str] = list(app.get("standards") or [])
    for k in ("referencedStandards", "testStandard", "standardNumber"):
        v = (extracted_fields.get(k) or {}).get("value")
        if v and v not in claimed_stds:
            claimed_stds.append(v)

    sources = (getattr(source_registry, "data", {}) or {}).get("sources", {}) if source_registry else {}
    matched_sources: List[Dict[str, Any]] = []

    for std in claimed_stds:
        norm_std = _normalize_std_code(std)
        std_num_match = re.search(r"IS\s*\d{3,5}", norm_std, flags=re.IGNORECASE)
        std_num = std_num_match.group(0).replace(" ", "") if std_num_match else norm_std
        for src_id, rec in sources.items():
            ref = str(rec.get("standard_or_qco_ref") or "")
            title = str(rec.get("document_title") or "")
            if std_num and (std_num in ref.replace(" ", "").upper() or std_num in title.replace(" ", "").upper()):
                matched_sources.append({
                    "sourceId": src_id,
                    "title": rec.get("document_title"),
                    "version": rec.get("version"),
                    "verificationStatus": rec.get("verification_status"),
                    "effectiveDate": rec.get("effective_date"),
                    "lastVerifiedDate": rec.get("last_verified_date"),
                    "isCatalogueMetadataOnly": rec.get("document_category") == "catalogue_metadata_only",
                    "officialSourceUrl": rec.get("official_source_url"),
                })

    if not matched_sources:
        return {
            "status": "REGULATORY_VERIFICATION_UNAVAILABLE",
            "claimedStandards": claimed_stds,
            "sources": [],
            "note": "Official QCO/standard verification record is unavailable in the local RegulatorySourceRegistry; cannot confirm mandatory applicability automatically.",
        }

    return {
        "status": "REGISTRY_RECORD_MATCHED",
        "claimedStandards": claimed_stds,
        "sources": matched_sources,
        "note": "Matched against local RegulatorySourceRegistry records. Official BIS Gazette / portal status should still be confirmed prior to submission.",
    }


def verify_document_authenticity(
    extraction: Dict[str, Any],
    doc_type: str,
) -> Dict[str, Any]:
    """
    Distinguish content validation, PDF digital signature presence, issuer verification,
    and official record verification. Never scrapes protected BIS portals.
    """
    sig_info = extraction.get("signatureInfo") or {}
    return {
        "authenticityStatus": "AUTHENTICITY_NOT_VERIFIED",
        "contentValidation": "PASSED" if extraction.get("extractionStatus") == "SUCCESS" else extraction.get("extractionStatus", "FAILED"),
        "digitalSignatureValidation": sig_info.get("status", "UNAVAILABLE"),
        "issuerVerification": "UNVERIFIED_NO_EXTERNAL_AUTHORITY_API",
        "officialRecordVerification": "UNVERIFIED_NO_BIS_PORTAL_API",
        "note": (
            f"Document content and format were inspected locally, but external {doc_type} issuer/BIS portal "
            "authenticity verification is not configured. A valid PDF or signature marker alone does not prove authenticity."
        ),
    }


def compute_validation_decision(
    extraction: Dict[str, Any],
    classification: Dict[str, Any],
    req_match: Dict[str, Any],
    consistency: Dict[str, Any],
    regulatory: Dict[str, Any],
    authenticity: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Deterministic validation rules for mandatory acceptance conditions.
    AI confidence alone never grants acceptance. Preserves full decision provenance.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    failed_checks: List[str] = []
    passed_checks: List[str] = list(req_match.get("matchedCriteria") or [])
    warnings: List[str] = list(classification.get("warnings") or [])
    warnings.extend(extraction.get("extractionLimitations") or [])
    warnings.extend(extraction.get("securityWarnings") or [])
    if req_match.get("usedUserCorrectedValues"):
        warnings.append("Matching used USER_CORRECTED metadata; user corrections are not independently verified facts.")

    reg_refs = [
        {"sourceId": s.get("sourceId"), "version": s.get("version")}
        for s in (regulatory.get("sources") or [])
    ]
    provenance = {
        "requirementId": req_match.get("requirementId"),
        "applicationId": req_match.get("applicationId"),
        "documentId": req_match.get("documentId"),
        "extractionConfidence": classification.get("confidence", 0.0),
        "evidenceSnippets": list(req_match.get("supportingEvidence") or []),
        "sourcePages": list(req_match.get("sourcePages") or []),
        "regulatorySourceRefs": reg_refs,
        "decisionTimestamp": now_iso,
        "ruleVersion": RULE_VERSION,
    }

    if extraction.get("extractionStatus") == "FAILED":
        failed_checks.append("Text/OCR extraction failed or file is corrupt/unreadable.")
        return {
            **provenance,
            "validationStatus": "EXTRACTION_FAILED",
            "canSatisfyRequirement": False,
            "passedChecks": [],
            "failedChecks": failed_checks,
            "warnings": list(dict.fromkeys(warnings)),
            "recommendedAction": "Upload a readable, non-corrupt PDF or clear high-resolution scan.",
        }

    if classification.get("isUnsuitable"):
        failed_checks.append(classification.get("unsuitableReason") or "Document classified as unsuitable personal/off-domain file.")
        return {
            **provenance,
            "validationStatus": "REJECTED_AS_UNSUITABLE",
            "canSatisfyRequirement": False,
            "passedChecks": [],
            "failedChecks": failed_checks,
            "warnings": list(dict.fromkeys(warnings)),
            "recommendedAction": "Remove this file and upload the genuine compliance document matching the requirement.",
        }

    if req_match.get("mismatches"):
        failed_checks.extend(req_match["mismatches"])

    if consistency.get("hasMaterialConflict"):
        for f in consistency.get("findings", []):
            if f.get("status") == "MATERIAL_CONFLICT":
                failed_checks.append(f["message"])

    if failed_checks:
        return {
            **provenance,
            "validationStatus": "ACTION_REQUIRED",
            "canSatisfyRequirement": False,
            "passedChecks": passed_checks,
            "failedChecks": failed_checks,
            "warnings": list(dict.fromkeys(warnings)),
            "recommendedAction": "Resolve the listed mismatches or upload a corrected replacement document.",
        }

    if classification.get("predictedType") == "Other Supporting Document" and classification.get("confidence", 0.0) < 0.35:
        warnings.append("Document classification confidence is below threshold; manual reviewer inspection required.")
        return {
            **provenance,
            "validationStatus": "MANUAL_REVIEW_REQUIRED",
            "canSatisfyRequirement": False,
            "passedChecks": passed_checks,
            "failedChecks": [],
            "warnings": list(dict.fromkeys(warnings)),
            "recommendedAction": "Manual BIS reviewer inspection required to confirm document suitability.",
        }

    if not req_match.get("isMatch"):
        warnings.append("Insufficient evidence beyond category match; manual reviewer inspection required.")
        return {
            **provenance,
            "validationStatus": "MANUAL_REVIEW_REQUIRED",
            "canSatisfyRequirement": False,
            "passedChecks": passed_checks,
            "failedChecks": [],
            "warnings": list(dict.fromkeys(warnings)),
            "recommendedAction": "Provide complete document evidence or request manual reviewer inspection.",
        }

    if regulatory.get("status") == "REGULATORY_VERIFICATION_UNAVAILABLE":
        warnings.append(regulatory.get("note", "Official regulatory verification unavailable."))

    if authenticity.get("authenticityStatus") == "AUTHENTICITY_NOT_VERIFIED":
        warnings.append("External issuer/BIS portal authenticity remains unverified.")

    if warnings:
        return {
            **provenance,
            "validationStatus": "VALIDATION_PASSED_WITH_WARNINGS",
            "canSatisfyRequirement": True,
            "passedChecks": passed_checks,
            "failedChecks": [],
            "warnings": list(dict.fromkeys(warnings)),
            "recommendedAction": "Automated checks passed with advisories; independent reviewer verification still required.",
        }

    return {
        **provenance,
        "validationStatus": "VALIDATION_PASSED",
        "canSatisfyRequirement": True,
        "passedChecks": passed_checks,
        "failedChecks": [],
        "warnings": [],
        "recommendedAction": "Automated checks passed; ready for independent reviewer verification.",
    }


def run_document_intelligence_pipeline(
    doc: Dict[str, Any],
    app: Dict[str, Any],
    requirement: Optional[Dict[str, Any]],
    app_docs: List[Dict[str, Any]],
    source_registry: Any = None,
    previous_intel: Optional[Dict[str, Any]] = None,
    user_corrected_fields: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Execute the full Stage 2.9.1 validation pipeline for a single document, preserving validation history."""
    prev = previous_intel if previous_intel is not None else (doc.get("intelligence") or None)
    corrected = user_corrected_fields if user_corrected_fields is not None else dict((prev or {}).get("userCorrectedFields") or {})

    extraction = extract_document_content(
        file_path=doc.get("filePath") or "",
        original_filename=doc.get("fileName") or doc.get("name") or "",
    )
    classification = classify_document(
        extracted_text=extraction.get("fullText") or "",
        filename=doc.get("fileName") or "",
        selected_category=doc.get("category") or "",
    )
    extracted_fields = extract_structured_fields(
        doc_type=classification.get("predictedType") or "Other Supporting Document",
        pages=extraction.get("pages") or [],
    )
    req_match = match_document_to_requirement(
        doc=doc,
        app=app,
        requirement=requirement,
        classification=classification,
        extracted_fields=extracted_fields,
        full_text=extraction.get("fullText") or "",
        user_corrected_fields=corrected,
    )
    provisional_doc = dict(doc)
    provisional_doc["intelligence"] = {"extractedFields": extracted_fields, "userCorrectedFields": corrected}
    combined_docs = [provisional_doc if d.get("id") == doc.get("id") else d for d in app_docs]
    if not any(d.get("id") == doc.get("id") for d in combined_docs):
        combined_docs.append(provisional_doc)

    consistency = check_cross_document_consistency(combined_docs)
    regulatory = validate_regulatory_alignment(app, extracted_fields, source_registry)
    authenticity = verify_document_authenticity(extraction, classification.get("predictedType") or "Document")
    decision = compute_validation_decision(
        extraction=extraction,
        classification=classification,
        req_match=req_match,
        consistency=consistency,
        regulatory=regulatory,
        authenticity=authenticity,
    )

    val_history = list((prev or {}).get("validationHistory") or [])
    if prev and prev.get("decision"):
        val_history.append({
            "validationVersion": prev.get("validationVersion", 1),
            "processedAt": prev.get("processedAt"),
            "validationStatus": (prev.get("decision") or {}).get("validationStatus"),
            "canSatisfyRequirement": (prev.get("decision") or {}).get("canSatisfyRequirement"),
            "regulatorySourceRefs": (prev.get("decision") or {}).get("regulatorySourceRefs", []),
            "ruleVersion": (prev.get("decision") or {}).get("ruleVersion"),
        })
    next_version = int((prev or {}).get("validationVersion", 0)) + 1

    return {
        "pipelineVersion": RULE_VERSION,
        "validationVersion": next_version,
        "processedAt": datetime.now(timezone.utc).isoformat(),
        "extraction": {
            "extractionStatus": extraction["extractionStatus"],
            "pageCount": extraction["pageCount"],
            "unreadablePages": extraction["unreadablePages"],
            "extractionLimitations": extraction["extractionLimitations"],
            "securityWarnings": extraction["securityWarnings"],
            "ocrUsed": extraction["ocrUsed"],
        },
        "classification": classification,
        "extractedFields": extracted_fields,
        "userCorrectedFields": corrected,
        "correctionHistory": list((prev or {}).get("correctionHistory") or []),
        "validationHistory": val_history,
        "requirementMatch": req_match,
        "crossDocumentConsistency": consistency,
        "regulatoryValidation": regulatory,
        "authenticityVerification": authenticity,
        "decision": decision,
    }
