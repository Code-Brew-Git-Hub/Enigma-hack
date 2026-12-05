import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.billing import charge_simulator, stand
from app.charge_execution import ChargeExecution
from app.contracts import ChargeSelection
from app.dialogue.routing import DialogueRoute, ParsedRequest, RequestSlots
from app.session import resolve_demo_session


QUERY = "Почему списали 79 ₽ вчера?"
REFUND = "Верните 79 ₽"


@pytest.fixture
def client():
    with TestClient(main.app) as connection:
        yield connection


def post(client, payload, token="demo-charge"):
    response = client.post("/api/chat", json=payload, headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    rows = [json.loads(line) for line in response.text.splitlines()]
    assert rows[0]["type"] == "accepted"
    assert [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
    assert len({r["turn_id"] for r in rows}) == 1
    return rows


def selection(result, index=1):
    state = result["charge"]
    return {"charge_selection": {"choice_set_id": state["choice_set_id"],
                                 "operation_id": state["choices"][index]["id"]}}


def test_choose_second_without_model_and_consume_pair_once(client, monkeypatch):
    first = post(client, {"text": QUERY})[-1]
    assert first["charge"]["status"] == "choose_operation"
    assert len(first["charge"]["choices"]) == 2
    picked = first["charge"]["choices"][1]

    def forbidden():
        raise AssertionError("A click must not initialize a model")

    monkeypatch.setattr(main, "model_connection", forbidden)
    result = post(client, selection(first))[-1]
    assert result["charge"]["status"] == "matched"
    assert result["mode"] == "simulator"
    assert picked["description"] in result["message"]
    assert result["turn_id"] != first["turn_id"]
    duplicate = post(client, selection(first))
    assert len(duplicate) == 2
    assert duplicate[-1]["charge"] == {"status": "invalid_selection", "choices": []}


def test_old_list_and_foreign_session_do_not_invalidate_current_list(client):
    old = post(client, {"text": QUERY})[-1]
    current = post(client, {"text": QUERY})[-1]
    assert old["charge"]["choice_set_id"] != current["charge"]["choice_set_id"]
    for payload, token in [(selection(old), "demo-charge"), (selection(current), "demo-b")]:
        result = post(client, payload, token)[-1]
        assert result["charge"] == {"status": "invalid_selection", "choices": []}
        assert "Кино" not in result["message"] and "Музыка" not in result["message"]
    assert post(client, selection(current))[-1]["charge"]["status"] == "matched"


def test_unknown_operation_cannot_be_substituted(client):
    result = post(client, {"text": QUERY})[-1]
    wrong = selection(result)
    wrong["charge_selection"]["operation_id"] = "synthetic-package"
    assert post(client, wrong)[-1]["charge"]["status"] == "invalid_selection"
    assert post(client, selection(result))[-1]["charge"]["status"] == "matched"


def test_selection_rechecks_current_detail_and_rejects_disappeared_operation(client, monkeypatch):
    first = post(client, {"text": QUERY})[-1]

    async def refreshed(session):
        return charge_simulator.TODAY, ()

    monkeypatch.setattr(charge_simulator, "read_detail", refreshed)
    assert post(client, selection(first))[-1]["charge"]["status"] == "invalid_selection"


def test_new_topic_and_expiration_remove_choice(client, monkeypatch):
    now = [0]
    monkeypatch.setitem(main.app.state._state, "charge_execution", ChargeExecution(clock=lambda: now[0]))
    first = post(client, {"text": QUERY})[-1]
    post(client, {"text": "Баланс"})
    assert post(client, selection(first))[-1]["charge"]["status"] == "invalid_selection"
    first = post(client, {"text": QUERY})[-1]
    now[0] = 300
    assert post(client, selection(first))[-1]["charge"]["status"] == "invalid_selection"


def test_period_followup_bypasses_model(client, monkeypatch):
    question = post(client, {"text": "Почему списали 79 ₽?"})[-1]
    assert question["charge"]["status"] == "clarify_period"

    def forbidden():
        raise AssertionError("Literal period answer must stay local")

    monkeypatch.setattr(main, "model_connection", forbidden)
    assert post(client, {"text": "вчера"})[-1]["charge"]["status"] == "choose_operation"


def test_amount_followup_preserves_period(client, monkeypatch):
    async def amount_route(text, **kwargs):
        return DialogueRoute("self", "find_charge", (ParsedRequest(
            intent="dispute_charge", goal="explain", slots=RequestSlots(date_text="вчера", amount_text="много")),))

    monkeypatch.setattr(main, "route_text", amount_route)
    assert post(client, {"text": "Списали много вчера"})[-1]["charge"]["status"] == "clarify_amount"
    assert post(client, {"text": "79 ₽"})[-1]["charge"]["status"] == "choose_operation"


@pytest.mark.parametrize("token,status", [("demo-charge-empty", "empty_period"), ("demo-charge", "not_found")])
def test_empty_and_no_matching_amount_are_distinct(client, token, status):
    assert post(client, {"text": "Почему списали 1 ₽ вчера?"}, token)[-1]["charge"]["status"] == status


def test_detail_failure_is_error_not_empty_period(client):
    rows = post(client, {"text": QUERY}, "demo-charge-error")
    assert rows[-1]["type"] == "error"
    assert rows[-1]["code"] == "charge_read_failed"


@pytest.mark.parametrize("payload", [{}, {"text": ""}, {"text": QUERY, "charge_selection": {"choice_set_id": "x", "operation_id": "y"}},
    {"charge_selection": {}}, {"charge_selection": {"choice_set_id": " ", "operation_id": "x"}},
    {"charge_selection": {"choice_set_id": "x", "operation_id": "y", "subscriber": "B"}},
    {"text": REFUND, "scenario": "accepted"}])
def test_input_has_exactly_one_valid_variant(client, payload):
    assert client.post("/api/chat", json=payload, headers={"Authorization": "Bearer demo-charge"}).status_code == 422


def test_invalid_session_stops_before_model_and_adapters(client, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid session reached execution")

    monkeypatch.setattr(main, "model_connection", forbidden)
    monkeypatch.setattr(charge_simulator, "read_detail", forbidden)
    monkeypatch.setattr(charge_simulator, "deliver", forbidden)
    for body in [{"text": QUERY}, {"text": REFUND}, {"charge_selection": {"choice_set_id": "x", "operation_id": "y"}}]:
        assert client.post("/api/chat", json=body, headers={"Authorization": "Bearer invalid"}).status_code == 401


@pytest.mark.parametrize("token,status", [("demo-handoff-accepted", "accepted"),
    ("demo-handoff-rejected", "rejected"), ("demo-handoff-timeout", "unknown")])
def test_three_delivery_outcomes_and_repeat_without_second_attempt(client, monkeypatch, caplog, token, status):
    attempts = []
    deliver = charge_simulator.deliver

    async def tracked(session, payload):
        attempts.append(payload)
        return await deliver(session, payload)

    monkeypatch.setattr(charge_simulator, "deliver", tracked)
    caplog.set_level("INFO", logger="uvicorn.error.enigma.execution")
    first = post(client, {"text": REFUND}, token)[-1]
    again = post(client, {"text": REFUND}, token)[-1]
    assert first["handoff"]["status"] == status
    assert again["handoff"] == first["handoff"]
    assert len(attempts) == 1
    assert attempts[0]["checked"] == []
    assert first["mode"] == "simulator"
    assert ("id" in first["handoff"]) == (status == "accepted")
    assert sum("event=handoff_attempt " in r.message for r in caplog.records) == 1
    assert "event=handoff_replay " in caplog.text
    assert token not in caplog.text and REFUND not in caplog.text


def test_handoff_contains_only_matched_operation_and_no_invented_check(client, monkeypatch):
    payloads = []
    deliver = charge_simulator.deliver

    async def tracked(session, payload):
        payloads.append(payload)
        return await deliver(session, payload)

    monkeypatch.setattr(charge_simulator, "deliver", tracked)
    choices = post(client, {"text": QUERY})[-1]
    chosen = choices["charge"]["choices"][1]
    post(client, selection(choices))
    post(client, {"text": REFUND})
    assert len(payloads[0]["checked"]) == 1
    assert chosen["description"] in payloads[0]["checked"][0]
    post(client, {"text": "Верните 129 ₽"})
    assert payloads[1]["checked"] == []


def test_stand_never_uses_synthetic_read_or_delivery(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Stand request reached simulator")

    monkeypatch.setenv("BILLING_MODE", "stand")
    monkeypatch.setattr(charge_simulator, "read_detail", forbidden)
    monkeypatch.setattr(charge_simulator, "deliver", forbidden)
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(base_url=stand.STAND_URL,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"owner": {"msisdn": "synthetic-owner"}}))))
    with TestClient(main.app) as client:
        assert post(client, {"text": QUERY}, "stand-only")[-1]["code"] == "charge_read_failed"
        assert "handoff" not in post(client, {"text": REFUND}, "stand-only")[-1]
        body = {"charge_selection": {"choice_set_id": "x", "operation_id": "y"}}
        assert post(client, body, "stand-only")[-1]["charge"]["status"] == "invalid_selection"


def test_late_query_does_not_restore_choices_after_newer_turn(monkeypatch):
    async def scenario():
        execution = ChargeExecution()
        session = resolve_demo_session("Bearer demo-charge")
        generation = execution.begin_turn("key", session.subscriber)
        original = charge_simulator.read_detail

        async def late(session):
            newer = execution.begin_turn("key", session.subscriber)
            execution.clear("key", session.subscriber, newer)
            return await original(session)

        monkeypatch.setattr(charge_simulator, "read_detail", late)
        rows = [json.loads(row) async for row in execution.find("key", session, uuid4(), generation, "вчера", "79 ₽")]
        assert rows[-1]["charge"]["status"] == "invalid_selection"
    asyncio.run(scenario())


def test_inflight_or_cancelled_delivery_cannot_start_second_attempt(monkeypatch):
    async def scenario():
        execution = ChargeExecution()
        session = resolve_demo_session("Bearer demo-charge")
        route = DialogueRoute("handoff", "offer_handoff", (ParsedRequest(intent="dispute_charge", goal="refund", slots=RequestSlots()),))
        first = execution.handoff("key", session, uuid4(), execution.begin_turn("key", session.subscriber), route, REFUND)
        await anext(first)  # Intent is registered, but the coroutine has not sent yet.
        await first.aclose()

        def forbidden(*args):
            raise AssertionError("Uncertain delivery must not be sent again")

        monkeypatch.setattr(charge_simulator, "deliver", forbidden)
        rows = [json.loads(row) async for row in execution.handoff("key", session, uuid4(), execution.begin_turn("key", session.subscriber), route, REFUND)]
        assert rows[-1]["handoff"]["status"] == "unknown"
    asyncio.run(scenario())
