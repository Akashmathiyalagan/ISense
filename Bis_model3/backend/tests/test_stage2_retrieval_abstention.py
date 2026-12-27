import pytest
from rag.engine import BISRAGEngine


@pytest.fixture(scope="module")
def rag_engine():
    return BISRAGEngine(use_dense=False)


def test_stage2_exact_standard_lookup(rag_engine):
    res = rag_engine.retrieve_with_scores("IS 16102 (Part 1):2012 LED lamps", top_k=5)
    assert res
    assert "IS 16102" in res[0].chunk.standard_code


def test_stage2_clause_retrieval(rag_engine):
    res = rag_engine.retrieve_with_scores(
        "Which clauses cover insulation resistance and mechanical strength in IS 374?",
        top_k=5,
    )
    assert res
    assert "IS 374" in res[0].chunk.standard_code


def test_stage2_incomplete_product_electric_fan_ranks_is374_first(rag_engine):
    res = rag_engine.retrieve_with_scores("electric fan", top_k=5)
    assert res
    assert "IS 374" in res[0].chunk.standard_code


def test_stage2_typo_query(rag_engine):
    res = rag_engine.retrieve_with_scores("lithum batery saftey standerd IS 16046", top_k=5)
    assert res
    assert "IS 16046" in res[0].chunk.standard_code


def test_stage2_out_of_corpus_turbopump_abstains(rag_engine):
    ans = rag_engine.answer_query("What are the requirements for cryogenic rocket fuel turbopumps?")
    assert ans["insufficient_evidence"] is True
    assert ans["confidence"] == 0.0
    assert "IS 16102" not in ans["content"]


def test_stage2_out_of_corpus_nuclear_abstains(rag_engine):
    ans = rag_engine.answer_query("BIS standard for nuclear reactor pressure vessels and uranium fuel rods")
    assert ans["insufficient_evidence"] is True
    assert ans["confidence"] == 0.0


def test_stage2_unindexed_standard_number_abstains(rag_engine):
    ans = rag_engine.answer_query("Explain the requirements of IS 999999")
    assert ans["insufficient_evidence"] is True
    assert ans["confidence"] == 0.0


def test_stage2_outdated_standard_query(rag_engine):
    ans = rag_engine.answer_query("Is IS 13252 Part 1 2010 still current or superseded by a newer edition?")
    assert ans["insufficient_evidence"] is False
    refs = " ".join(s.get("documentRef") or "" for s in ans["sources"])
    assert "IS 13252" in refs


def test_stage2_multi_standard_comparison(rag_engine):
    ans = rag_engine.answer_query("Compare IS 16102 and IS 13252.")
    assert ans["insufficient_evidence"] is False
    refs = " ".join(s.get("documentRef") or "" for s in ans["sources"])
    assert "IS 16102" in refs
    assert "IS 13252" in refs


def test_stage2_confidence_varies_with_evidence(rag_engine):
    strong = rag_engine.answer_query("IS 16102 (Part 1):2012 LED lamps")
    general = rag_engine.answer_query("What is the purpose of BIS certification?")
    ooc = rag_engine.answer_query("cryogenic rocket fuel turbopumps")
    assert strong["confidence"] > 0.0
    assert general["confidence"] > 0.0
    assert ooc["confidence"] == 0.0
    assert strong["confidence"] != general["confidence"]
