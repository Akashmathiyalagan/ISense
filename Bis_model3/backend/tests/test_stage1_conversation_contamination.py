import pytest
from rag.conversation import (
    ConversationalBISAssistant,
    ConversationStore,
    extract_product_entity,
    extract_standard_codes,
)
from rag.engine import BISRAGEngine


@pytest.fixture
def isolated_assistant(tmp_path):
    engine = BISRAGEngine(use_dense=False)
    assistant = ConversationalBISAssistant(engine)
    assistant.store = ConversationStore(str(tmp_path))
    return assistant


def test_1_led_lamp_to_unrelated_topic_switch(isolated_assistant):
    conv_id = "stage1-topic-switch"
    r1 = isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="What BIS standard applies to a 9W LED lamp?",
        user_id="user-1",
    )
    assert any("IS 16102" in (s.get("documentRef") or "") for s in r1["sources"])

    r2 = isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="What are the requirements for cryogenic rocket fuel turbopumps?",
        user_id="user-1",
    )
    state = isolated_assistant.store.get(conv_id)
    assert state is not None
    assert state.product_name != "led lamp"
    assert state.candidate_standard is None
    assert "IS 16102" not in r2["content"]


def test_2_explicit_comparison_of_two_standards(isolated_assistant):
    conv_id = "stage1-compare"
    # Prime conversation with a prior product to verify comparison ignores stale filter
    isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="What BIS standard applies to a 9W LED lamp?",
        user_id="user-1",
    )
    res = isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="Compare IS 16102 and IS 13252.",
        user_id="user-1",
    )
    refs = " ".join(s.get("documentRef") or "" for s in res["sources"])
    assert "IS 16102" in refs
    assert "IS 13252" in refs


def test_3_standard_numbers_not_classified_as_products():
    for text in [
        "Explain the requirements of IS 999999",
        "Tell me about IS 161",
        "What about IS 13252 Part 1?",
        "IS 999999",
    ]:
        prod, _ = extract_product_entity(text)
        assert prod is None, f"Standard identifier '{text}' misclassified as product '{prod}'"

    codes = extract_standard_codes("Compare IS 16102 and IS 13252.")
    assert codes == ["IS 16102", "IS 13252"]


def test_4_normal_followup_retains_context(isolated_assistant):
    conv_id = "stage1-followup"
    isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="Explain the scope of IS 16102 for LED lamps.",
        user_id="user-1",
    )
    r2 = isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="Which clause explains the scope?",
        user_id="user-1",
    )
    refs = " ".join(s.get("documentRef") or "" for s in r2["sources"])
    assert "IS 16102" in refs


def test_5_new_independent_question_clears_product_bias(isolated_assistant):
    conv_id = "stage1-independent"
    isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="What BIS standard applies to a 9W LED lamp?",
        user_id="user-1",
    )
    r2 = isolated_assistant.process_turn(
        conversation_id=conv_id,
        message="What is the purpose of BIS certification?",
        user_id="user-1",
    )
    state = isolated_assistant.store.get(conv_id)
    assert state is not None
    assert state.product_name is None
    assert r2["sources"]


def test_6_missing_product_information_prompts_clarification(isolated_assistant):
    res = isolated_assistant.process_turn(
        conversation_id="stage1-missing-prod",
        message="What are all the documents needed to register my product?",
        user_id="user-1",
    )
    assert res["status"] == "awaiting_clarification"
    assert "what product" in res["content"].lower()


def test_7_two_users_separate_conversations(isolated_assistant):
    isolated_assistant.process_turn(
        conversation_id="shared-conv-id",
        message="What BIS standard applies to a 9W LED lamp?",
        user_id="user-A",
    )
    with pytest.raises(PermissionError):
        isolated_assistant.process_turn(
            conversation_id="shared-conv-id",
            message="Which clause explains the scope?",
            user_id="user-B",
        )
