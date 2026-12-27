import pytest
from rag.engine import BISRAGEngine
from rag.llm_provider import MockLLMProvider


@pytest.fixture(scope="module")
def rag_engine():
    return BISRAGEngine(use_dense=False, llm_provider=MockLLMProvider())


def test_task2_crash_headgear_retrieves_is4151_protective_helmets(rag_engine):
    ans = rag_engine.answer_query("crash headgear for motorcycle riders certification")
    assert ans["insufficient_evidence"] is False
    assert ans["confidence"] > 0.0
    refs = " ".join(s.get("documentRef") or "" for s in ans["sources"])
    assert "IS 4151" in refs


def test_task2_unrelated_space_gear_still_abstains(rag_engine):
    ans = rag_engine.answer_query("astronaut EVA spacewalk helmet pressurization suit")
    assert ans["insufficient_evidence"] is True
    assert ans["confidence"] == 0.0
