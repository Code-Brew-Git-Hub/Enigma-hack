from app.dialogue_state import DialogueStateStore, session_fingerprint


def test_state_expires_and_is_consumed_once():
    now = [0]
    store = DialogueStateStore(ttl_seconds=5, clock=lambda: now[0])
    generation, _ = store.begin("token", "A")
    store.remember("token", generation, "balance_or_data")
    assert store.begin("token", "A")[1] == "balance_or_data"
    assert store.begin("token", "A")[1] is None
    generation, _ = store.begin("token", "A")
    store.remember("token", generation, "balance_or_data")
    now[0] = 5
    assert store.begin("token", "A")[1] is None


def test_verified_subject_change_discards_pending_question():
    store = DialogueStateStore()
    generation, _ = store.begin("token", "A")
    store.remember("token", generation, "balance_or_data")
    assert store.begin("token", "B")[1] is None
    assert store.begin("token", "A")[1] is None


def test_late_route_cannot_restore_context_after_newer_turn():
    store = DialogueStateStore()
    old, _ = store.begin("token", "A")
    current, _ = store.begin("token", "A")
    store.remember("token", current, None)
    store.remember("token", old, "balance_or_data")
    assert store.begin("token", "A")[1] is None


def test_capacity_eviction_does_not_restore_late_context():
    store = DialogueStateStore(max_sessions=1)
    old, _ = store.begin("first", "A")
    store.begin("second", "B")
    store.remember("first", old, "balance_or_data")
    assert store.begin("first", "A")[1] is None


def test_fingerprint_uses_token_and_mode_without_retaining_authorization():
    key = session_fingerprint("Bearer stand-secret", "stand")
    assert len(key) == 64
    assert "stand-secret" not in key
    assert key == session_fingerprint("bearer stand-secret", "stand")
    assert key != session_fingerprint("Bearer stand-secret", "simulator")
    assert key != session_fingerprint("Bearer other-secret", "stand")
