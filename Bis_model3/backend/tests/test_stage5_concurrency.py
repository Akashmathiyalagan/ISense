import concurrent.futures
import json
import multiprocessing
import os
import sys
from pathlib import Path

from rag.conversation import ConversationalBISAssistant, ConversationStore
from rag.engine import BISRAGEngine


def _mp_worker_different_convo(storage_dir: str, backend_dir: str, idx: int):
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    from rag.conversation import ConversationStore
    store = ConversationStore(storage_dir)
    st = store.get_or_create(f"mp-diff-{idx}", user_id=f"user-{idx}", channel="web")
    st.add_turn("user", f"Question {idx}")
    st.add_turn("assistant", f"Answer {idx}")
    store.save(st)


def _mp_worker_same_convo(storage_dir: str, backend_dir: str, idx: int):
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    from rag.conversation import ConversationStore
    store = ConversationStore(storage_dir)
    st = store.get_or_create("mp-shared", user_id="owner-user", channel="web")
    st.add_turn("user", f"MP Turn {idx}")
    store.save(st)


def test_task1_multithread_different_conversations(tmp_path):
    engine = BISRAGEngine(use_dense=False)
    assistant = ConversationalBISAssistant(engine)
    assistant.store = ConversationStore(str(tmp_path))

    def run_user(idx: int):
        conv_id = f"conc-conv-{idx}"
        res = assistant.process_turn(
            conversation_id=conv_id,
            message="What is the insulation resistance under IS 16102?",
            user_id=f"user-{idx}",
        )
        return conv_id, res

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(run_user, range(12)))

    assert len(results) == 12
    for conv_id, res in results:
        assert res["content"]
        state = assistant.store.get(conv_id)
        assert state is not None
        assert len(state.turns) >= 2

    files = os.listdir(tmp_path)
    assert not any(f.endswith(".tmp") or f.endswith(".lock") for f in files)
    with open(tmp_path / "conversations.json", "r", encoding="utf-8") as f:
        persisted = json.load(f)
    assert len(persisted) == 12


def test_task1_multithread_same_conversation(tmp_path):
    store = ConversationStore(str(tmp_path))
    init_state = store.get_or_create("shared-mt", user_id="owner-1", channel="web")
    store.save(init_state)

    def append_turn(idx: int):
        st = store.get_or_create("shared-mt", user_id="owner-1", channel="web")
        st.add_turn("user", f"Thread turn {idx}")
        store.save(st)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(append_turn, range(16)))

    with open(tmp_path / "conversations.json", "r", encoding="utf-8") as f:
        persisted = json.load(f)
    assert persisted["shared-mt"]["user_id"] == "owner-1"
    assert len(persisted["shared-mt"]["turns"]) == 16


def test_task1_multiprocess_different_and_same_conversations(tmp_path):
    backend_dir = str(Path(__file__).resolve().parents[1])
    ctx = multiprocessing.get_context("spawn")

    # 1. Different conversations across 4 processes
    procs_diff = [
        ctx.Process(target=_mp_worker_different_convo, args=(str(tmp_path), backend_dir, i))
        for i in range(4)
    ]
    for p in procs_diff:
        p.start()
    for p in procs_diff:
        p.join(timeout=20)
        assert p.exitcode == 0

    # 2. Same conversation across 4 processes (pre-seed owner first)
    store = ConversationStore(str(tmp_path))
    shared = store.get_or_create("mp-shared", user_id="owner-user", channel="web")
    store.save(shared)

    procs_same = [
        ctx.Process(target=_mp_worker_same_convo, args=(str(tmp_path), backend_dir, i))
        for i in range(4)
    ]
    for p in procs_same:
        p.start()
    for p in procs_same:
        p.join(timeout=20)
        assert p.exitcode == 0

    with open(tmp_path / "conversations.json", "r", encoding="utf-8") as f:
        persisted = json.load(f)

    for i in range(4):
        assert f"mp-diff-{i}" in persisted
        assert persisted[f"mp-diff-{i}"]["user_id"] == f"user-{i}"
        assert len(persisted[f"mp-diff-{i}"]["turns"]) == 2

    assert persisted["mp-shared"]["user_id"] == "owner-user"
    assert len(persisted["mp-shared"]["turns"]) == 4
    assert not any(f.endswith(".tmp") or f.endswith(".lock") for f in os.listdir(tmp_path))
