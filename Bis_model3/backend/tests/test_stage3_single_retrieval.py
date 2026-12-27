import pytest
from rag.conversation import ConversationalBISAssistant, ConversationStore
from rag.engine import BISRAGEngine


def test_stage3_single_retrieval_per_turn(tmp_path, monkeypatch):
    engine = BISRAGEngine(use_dense=False)
    assistant = ConversationalBISAssistant(engine)
    assistant.store = ConversationStore(str(tmp_path))

    call_count = 0
    orig_search = engine.index.search

    def counted_search(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return orig_search(*args, **kwargs)

    monkeypatch.setattr(engine.index, "search", counted_search)

    res = assistant.process_turn(
        conversation_id="stage3-single-retrieval",
        message="What is the insulation resistance under IS 16102?",
        user_id="user-1",
    )
    assert call_count == 1, f"Expected exactly 1 index.search call per turn, got {call_count}"
    assert res["sources"]
    assert res["insufficient_evidence"] is False
    for src in res["sources"]:
        assert "id" in src and "title" in src and "documentRef" in src and "excerpt" in src


def test_stage3_followup_runs_fresh_retrieval(tmp_path, monkeypatch):
    engine = BISRAGEngine(use_dense=False)
    assistant = ConversationalBISAssistant(engine)
    assistant.store = ConversationStore(str(tmp_path))

    call_count = 0
    orig_search = engine.index.search

    def counted_search(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return orig_search(*args, **kwargs)

    monkeypatch.setattr(engine.index, "search", counted_search)

    assistant.process_turn("stage3-followup", "Explain the scope of IS 16102 for LED lamps.", user_id="user-1")
    assistant.process_turn("stage3-followup", "Which clause explains the scope?", user_id="user-1")
    assert call_count == 2
