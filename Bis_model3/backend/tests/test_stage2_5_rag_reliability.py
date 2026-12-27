import os
from unittest.mock import MagicMock

import pytest

from rag.engine import BISRAGEngine, _validate_llm_output
from rag.ingestion import RegulatoryIngestionPipeline, extract_text_from_pdf
from rag.llm_provider import GeminiLLMProvider, MockLLMProvider, OpenAILLMProvider
from rag.models import KnowledgeChunk
from rag.product_autocomplete import ProductAutocompleteService
from rag.source_registry import RegulatorySourceRegistry


def _make_valid_text_pdf(path: str, text: str = "BIS IS 16102 LED Lamp Safety Requirements Clause 1") -> None:
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >> endobj\n"
        + f"4 0 obj << /Length {len(content)} >> stream\n".encode("ascii")
        + content
        + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000241 00000 n \n0000000340 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n410\n%%EOF\n"
    )
    with open(path, "wb") as f:
        f.write(pdf)


def test_explicit_tfidf_bm25_mode():
    engine = BISRAGEngine(llm_provider=MockLLMProvider())
    assert engine.index.index_mode == "tfidf_bm25"
    assert engine.index.is_indexed is True
    assert len(engine.chunks) > 0


def test_pdf_ingestion_valid_empty_and_corrupt(tmp_path):
    pipeline = RegulatoryIngestionPipeline(storage_dir=str(tmp_path))

    # Valid text-based PDF
    valid_pdf = tmp_path / "valid_bis.pdf"
    _make_valid_text_pdf(str(valid_pdf))
    extracted, pages = extract_text_from_pdf(str(valid_pdf))
    assert "IS 16102" in extracted
    assert len(pages) == 1
    _, chunks, status = pipeline.ingest_file(str(valid_pdf))
    assert status["status"] == "success"
    assert len(chunks) >= 1

    # Empty 0-byte PDF -> rejected
    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        extract_text_from_pdf(str(empty_pdf))
    _, _, empty_status = pipeline.ingest_file(str(empty_pdf))
    assert empty_status["status"] == "error"

    # Corrupt non-PDF bytes renamed to .pdf -> rejected (not decoded as raw binary)
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"NOT_A_PDF_BINARY_GARBAGE_1234567890_ABCDEFGHIJKLMNOP")
    with pytest.raises(ValueError, match="Invalid PDF signature"):
        extract_text_from_pdf(str(corrupt_pdf))
    _, _, corrupt_status = pipeline.ingest_file(str(corrupt_pdf))
    assert corrupt_status["status"] == "error"


def test_regulatory_source_registry_and_version_history(tmp_path):
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    doc_file = docs_dir / "IS_TEST_2025.md"
    doc_file.write_text(
        "---\ndocument_id: DOC-TEST-1\nstandard_code: IS 9999 : 2025\nstandard_title: Test Standard\n"
        "authority: BIS\npublication_date: 2025-01-01\nsource_url: https://www.services.bis.gov.in\n"
        "verification_status: verified_official_record\nversion: 1.0\n---\n\n## Clause 1\nTest scope.\n",
        encoding="utf-8",
    )

    reg = RegulatorySourceRegistry(storage_dir=str(tmp_path))
    rep1 = reg.sync_from_directory(str(docs_dir))
    assert rep1["totalSources"] == 1
    assert rep1["activeCount"] == 1
    assert "effective_date" in rep1["sources"][0]["missingMetadataFields"]

    # Update document -> historical version preserved as SUPERSEDED
    doc_file.write_text(
        "---\ndocument_id: DOC-TEST-1\nstandard_code: IS 9999 : 2025\nstandard_title: Test Standard\n"
        "authority: BIS\npublication_date: 2025-01-01\nsource_url: https://www.services.bis.gov.in\n"
        "verification_status: verified_official_record\nversion: 2.0\n---\n\n## Clause 1\nUpdated scope.\n",
        encoding="utf-8",
    )
    rep2 = reg.sync_from_directory(str(docs_dir))
    assert len(rep2["sources"][0]["historicalVersions"]) == 1
    assert rep2["sources"][0]["historicalVersions"][0]["status"] == "SUPERSEDED"


def test_llm_provider_fallback_and_secret_masking():
    # Mock Gemini failure with an embedded API key -> must fallback and mask key
    fake_secret = "AIzaSyFakeSecretKey1234567890ABCDEF"
    provider = GeminiLLMProvider(api_key=fake_secret, max_retries=0)
    provider.client = MagicMock()
    provider.client.models.generate_content.side_effect = RuntimeError(f"403 key={fake_secret}")

    raw_res = provider.generate_raw("test prompt")
    assert raw_res.is_success is False
    assert fake_secret not in (raw_res.error_message or "")

    engine = BISRAGEngine(llm_provider=provider)
    rag_res = engine.answer_query("Explain IS 16102 for LED lamps")
    assert rag_res["insufficient_evidence"] is False
    assert fake_secret not in rag_res["content"]

    # Autocomplete uses provider.generate_raw safely
    auto = ProductAutocompleteService(rag_engine=engine)
    assert auto._gemini_supplement("custom industrial widget") is None

    # OpenAI error path masks secrets too
    oai = OpenAILLMProvider(api_key="sk-TestSecret1234567890ABCDEF")
    from unittest.mock import patch
    with patch("httpx.Client") as mock_http:
        mock_http.return_value.__enter__.return_value.post.side_effect = RuntimeError("Bearer sk-TestSecret1234567890ABCDEF")
        res = oai.generate("q", "sys", [])
        assert res.is_success is False
        assert "sk-TestSecret" not in (res.error_message or "")


def test_rag_evaluation_suite_10_cases():
    engine = BISRAGEngine(llm_provider=MockLLMProvider())

    eval_cases = [
        {"query": "Explain IS 16102 safety requirements", "expect_abstain": False, "expected_std": "16102"},
        {"query": "Which BIS standard applies to a 9W LED lamp?", "expect_abstain": False, "expected_std": "16102"},
        {"query": "Is IS 16102 covered by CRS or QCO?", "expect_abstain": False, "expected_std": "16102"},
        {"query": "What documents are required for BIS Scheme I ISI certification?", "expect_abstain": False, "expected_std": "Scheme"},
        {"query": "Compare BIS Scheme I and Scheme II", "expect_abstain": False, "expected_std": "Scheme"},
        {"query": "Does IS 9873 toy safety apply to adult hobby remote control cars?", "expect_abstain": True, "expected_std": None},
        {"query": "What are the requirements of IS 999999?", "expect_abstain": True, "expected_std": None},
        {"query": "What BIS standard applies to cryogenic rocket fuel turbopumps?", "expect_abstain": True, "expected_std": None},
        {"query": "Which BIS standard applies to motorcycle protective helmets?", "expect_abstain": False, "expected_std": "4151"},
        {"query": "What standard applies to electrical appliance?", "expect_abstain": True, "expected_std": None},
    ]

    abstention_correct = 0
    retrieval_hits = 0
    retrieval_total = 0

    for case in eval_cases:
        res = engine.answer_query(case["query"])
        if res["insufficient_evidence"] == case["expect_abstain"]:
            abstention_correct += 1
        if case["expected_std"]:
            retrieval_total += 1
            joined_refs = " ".join(
                f"{s.get('title', '')} {s.get('documentRef', '')}" for s in res.get("sources", [])
            )
            if case["expected_std"].lower() in joined_refs.lower():
                retrieval_hits += 1

    # Superseded source warning validation
    sup_chunk = KnowledgeChunk(
        chunk_id="chk-sup-1",
        document_id="DOC-SUP",
        standard_code="IS 9999 : 2010",
        standard_title="Superseded Test",
        clause="Clause 1",
        content="Old text",
        category="Test",
        authority="BIS",
        status="SUPERSEDED",
        source_url="https://www.services.bis.gov.in",
    )
    _, warnings = _validate_llm_output("According to IS 9999 : 2010 Clause 1, old rules apply.", "IS 9999", [sup_chunk])
    assert any("SUPERSEDED" in w for w in warnings)

    assert abstention_correct == len(eval_cases)
    assert retrieval_hits == retrieval_total
