from app.dialogue_state import DialogueStateStore, session_fingerprint
from app.dialogue.routing import ParsedRequest, RequestSlots


def test_state_expires_and_is_consumed_once():
    now = [0]
    store = DialogueStateStore(ttl_seconds=5, clock=lambda: now[0])
    generation, _, _ = store.begin("token", "A")
    store.remember("token", generation, "balance_or_data")
    assert store.begin("token", "A")[1] == "balance_or_data"
    assert store.begin("token", "A")[1] is None
    generation, _, _ = store.begin("token", "A")
    store.remember("token", generation, "balance_or_data")
    now[0] = 5
    assert store.begin("token", "A")[1] is None


def test_verified_subject_change_discards_pending_question():
    store = DialogueStateStore()
    generation, _, _ = store.begin("token", "A")
    store.remember("token", generation, "balance_or_data")
    assert store.begin("token", "B")[1] is None
    assert store.begin("token", "A")[1] is None


def test_late_route_cannot_restore_context_after_newer_turn():
    store = DialogueStateStore()
    old, _, _ = store.begin("token", "A")
    current, _, _ = store.begin("token", "A")
    store.remember("token", current, None)
    store.remember("token", old, "balance_or_data")
    assert store.begin("token", "A")[1] is None


def test_capacity_eviction_does_not_restore_late_context():
    store = DialogueStateStore(max_sessions=1)
    old, _, _ = store.begin("first", "A")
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


def mixed_requests():
    return (
        ParsedRequest(intent="check_balance", goal="read", slots=RequestSlots()),
        ParsedRequest(intent="dispute_charge", goal="explain", slots=RequestSlots(amount_text="79 ₽")),
    )


def test_mixed_state_preserves_order_copies_parameters_and_consumes_once():
    store = DialogueStateStore()
    requests = mixed_requests()
    generation, _, _ = store.begin("token", "A")
    store.remember("token", generation, None, requests)
    requests[1].slots.amount_text = "999 ₽"
    _, pending, selected = store.begin("token", "A")
    assert pending is None
    assert [request.intent for request in selected] == ["check_balance", "dispute_charge"]
    assert selected[1].slots.amount_text == "79 ₽"
    assert store.begin("token", "A")[2] == ()


def test_late_mixed_route_cannot_restore_context_after_newer_turn():
    store = DialogueStateStore()
    old, _, _ = store.begin("token", "A")
    current, _, _ = store.begin("token", "A")
    store.remember("token", current, "balance_or_data")
    store.remember("token", old, None, mixed_requests())
    _, pending, selected = store.begin("token", "A")
    assert pending == "balance_or_data"
    assert selected == ()


def test_evicted_mixed_state_cannot_be_restored_by_late_route():
    store = DialogueStateStore(max_sessions=1)
    old, _, _ = store.begin("first", "A")
    store.begin("second", "B")
    store.remember("first", old, None, mixed_requests())
    assert store.begin("first", "A")[2] == ()
