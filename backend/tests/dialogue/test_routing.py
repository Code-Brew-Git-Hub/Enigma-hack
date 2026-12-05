import asyncio
import json

import httpx
import pytest

from app.dialogue.routing import route_text


def run_turn(text, handler):
    async def turn():
        async with httpx.AsyncClient(
            base_url="https://model.example/v1", transport=httpx.MockTransport(handler)
        ) as client:
            return await route_text(text, client=client, model="test-model")

    return asyncio.run(turn())


def model_response(*requests):
    content = json.dumps({"requests": requests}, ensure_ascii=False)
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def test_balance_route_uses_agreed_parse():
    payload = {"intent": "check_balance", "goal": "read", "slots": {}}
    calls = []

    def handler(request):
        calls.append(request.url.path)
        body = json.loads(request.content)
        assert body["model"] == "test-model"
        assert body["messages"][-1] == {"role": "user", "content": "скока денег осталось"}
        return model_response(payload)

    route = run_turn("скока денег осталось", handler)

    assert calls == ["/v1/chat/completions"]
    assert (route.decision, route.next_step) == ("self", "read_balance")
    assert route.requests[0].model_dump(exclude_unset=True) == payload


@pytest.mark.parametrize(
    ("text", "intent", "goal", "slots", "decision", "next_step", "question"),
    [
        ("сколько осталось?", "unknown", "clarify_balance_or_data", {}, "clarify", "ask", "Деньги или гигабайты?"),
        ("инет вообще не грузит", "internet_not_working", "diagnose", {}, "self", "diagnose_internet", None),
        ("за что сняли 100 ₽?", "dispute_charge", "explain", {"amount_text": "100 ₽"}, "self", "find_charge", None),
        ("верните 100 ₽", "dispute_charge", "refund", {"amount_text": "100 ₽"}, "handoff", "offer_handoff", None),
    ],
)
def test_routes(text, intent, goal, slots, decision, next_step, question):
    route = run_turn(text, lambda _: model_response({"intent": intent, "goal": goal, "slots": slots}))

    assert (route.decision, route.next_step, route.question) == (decision, next_step, question)


@pytest.mark.parametrize(
    "payload",
    [
        {"intent": "check_balance", "goal": "read", "slots": {"subscriber_id": "9000000001"}},
        {"intent": "check_balance", "goal": "refund", "slots": {}},
        {"intent": "dispute_charge", "goal": "explain", "slots": {"amount_text": "100 ₽"}},
    ],
)
def test_invalid_parse_cannot_select_a_route(payload):
    route = run_turn("что произошло?", lambda _: model_response(payload))

    assert (route.decision, route.next_step, route.requests) == ("clarify", "ask", ())


def test_timeout_or_invalid_json_asks_for_clarification():
    def timeout(request):
        raise httpx.ReadTimeout("test timeout", request=request)

    def invalid_json(_):
        return httpx.Response(200, json={"choices": [{"message": {"content": "not JSON"}}]})

    for handler in (timeout, invalid_json):
        route = run_turn("скока денег осталось", handler)
        assert (route.decision, route.next_step) == ("clarify", "ask")


def test_multiple_requests_ask_which_to_handle_first():
    route = run_turn(
        "сколько денег осталось и за что списали?",
        lambda _: model_response(
            {"intent": "check_balance", "goal": "read", "slots": {}},
            {"intent": "dispute_charge", "goal": "explain", "slots": {}},
        ),
    )

    assert route.decision == "clarify"
    assert route.question == "Какой вопрос разобрать первым?"
    assert len(route.requests) == 2


def test_request_with_an_explicit_phone_number_stays_local():
    def handler(_):
        pytest.fail("a request with a phone number must stay on the server")

    route = run_turn("скажи баланс +7 (900) 000-00-01", handler)

    assert (route.decision, route.next_step) == ("clarify", "ask")


def test_labelled_code_is_removed_from_model_input():
    def handler(request):
        user_text = json.loads(request.content)["messages"][-1]["content"]
        assert user_text == "сколько денег осталось?"
        return model_response({"intent": "check_balance", "goal": "read", "slots": {}})

    route = run_turn("код из СМС: 123456, сколько денег осталось?", handler)

    assert route.next_step == "read_balance"


def test_a_labelled_secret_without_a_question_stays_local():
    def forbidden(_):
        pytest.fail("A secret-only message must not reach the model")

    route = run_turn("код из СМС: 123456", forbidden)
    assert (route.decision, route.next_step) == ("clarify", "ask")
