import asyncio
import json
from typing import get_args

import httpx
import pytest

from app.dialogue.intents import Intent, ROUTES
from app.dialogue.routing import route_text


def run_turn(text, handler, **context):
    async def turn():
        async with httpx.AsyncClient(
            base_url="https://model.example/v1", transport=httpx.MockTransport(handler)
        ) as client:
            return await route_text(text, client=client, model="test-model", **context)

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
    assert route.mixed_choice_question == (
        "Какой вопрос разобрать первым? Ответьте номером.\n"
        "1. Проверить баланс\n"
        "2. Объяснить списание"
    )
    assert route.mixed_choices == ("Проверить баланс", "Объяснить списание")
    assert len(route.requests) == 2


def test_distinct_account_reads_share_a_route_without_a_selection_prompt():
    route = run_turn(
        "Покажите остаток пакета, тариф и баланс",
        lambda _: model_response(
            {"intent": "package_status", "goal": "read", "slots": {}},
            {"intent": "check_tariff", "goal": "read", "slots": {}},
            {"intent": "check_balance", "goal": "read", "slots": {}},
        ),
    )

    assert (route.decision, route.next_step) == ("self", "read_account_overview")
    assert [request.intent for request in route.requests] == ["package_status", "check_tariff", "check_balance"]
    assert route.mixed_choice_question is None


def test_account_read_and_kb_request_still_ask_for_a_choice():
    route = run_turn(
        "Где APN на Android и какой тариф?",
        lambda _: model_response(
            {"intent": "device_settings", "goal": "guide", "slots": {"device_text": "Android"}},
            {"intent": "check_tariff", "goal": "read", "slots": {}},
        ),
    )

    assert (route.decision, route.next_step) == ("clarify", "ask")
    assert len(route.mixed_choices) == 2


@pytest.fixture
def mixed_requests():
    return run_turn(
        "Проверьте баланс, а ещё я хочу вернуть 79 ₽",
        lambda _: model_response(
            {"intent": "check_balance", "goal": "read", "slots": {}},
            {"intent": "dispute_charge", "goal": "refund", "slots": {"amount_text": "79 ₽"}},
        ),
    ).requests


@pytest.mark.parametrize(("reply", "decision", "next_step", "selected"), [
    ("Первое", "self", "read_balance", 0),
    (" Второй вопрос! ", "handoff", "offer_handoff", 1),
    ("2", "handoff", "offer_handoff", 1),
])
def test_ordinal_reply_keeps_the_selected_request(mixed_requests, reply, decision, next_step, selected):
    def forbidden(_):
        pytest.fail("A valid ordinal reply must not send requests to the model")

    route = run_turn(reply, forbidden, pending_mixed_requests=mixed_requests)

    assert (route.decision, route.next_step) == (decision, next_step)
    assert route.requests == (mixed_requests[selected],)
    assert route.mixed_choices == ()
    assert route.mixed_choice_question is None


def test_unavailable_ordinal_leaves_the_mixed_question_open(mixed_requests):
    def forbidden(_):
        pytest.fail("An ordinal outside the given choices must stay local")

    route = run_turn("третье", forbidden, pending_mixed_requests=mixed_requests)

    assert (route.decision, route.next_step) == ("clarify", "ask")
    assert route.requests == mixed_requests
    assert route.mixed_choices == ("Проверить баланс", "Обсудить возврат списания")


def test_identical_choice_labels_require_one_question():
    route = run_turn(
        "Объясните списания на 79 ₽ и на 20 ₽",
        lambda _: model_response(
            {"intent": "dispute_charge", "goal": "explain", "slots": {"amount_text": "79 ₽"}},
            {"intent": "dispute_charge", "goal": "explain", "slots": {"amount_text": "20 ₽"}},
        ),
    )

    assert route.decision == "clarify"
    assert route.mixed_choices == ()
    assert route.mixed_choice_question is None
    assert len(route.requests) == 2
    assert "отдельным сообщением" in route.question


@pytest.mark.parametrize(("text", "use_pending"), [("Первое", False), ("У меня не работает интернет", True)])
def test_missing_context_or_new_topic_uses_the_model(mixed_requests, text, use_pending):
    calls = []

    def classify(request):
        calls.append(json.loads(request.content)["messages"][-1]["content"])
        return model_response({"intent": "internet_not_working", "goal": "diagnose", "slots": {}})

    route = run_turn(text, classify, pending_mixed_requests=mixed_requests if use_pending else ())

    assert calls == [text]
    assert route.next_step == "diagnose_internet"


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


def test_route_catalog_covers_all_case_intents():
    intents = set(get_args(Intent))
    assert len(intents) == 16
    assert {intent for intent, _ in ROUTES} == intents


@pytest.mark.parametrize(
    ("text", "intent", "goal", "slots", "decision", "next_step"),
    [
        ("Инет отвалился", "internet_not_working", "diagnose", {}, "self", "diagnose_internet"),
        ("Какой у меня тариф на сегодня?", "check_tariff", "read", {}, "self", "read_tariff"),
        ("Звонки не проходят совсем", "no_connection", "diagnose", {}, "handoff", "offer_handoff"),
        ("За что сняли плату утром?", "dispute_charge", "explain", {"date_text": "утром"}, "self", "find_charge"),
        (
            "Утром пополнил на 120 ₽, денег нет", "payment_not_credited", "diagnose",
            {"date_text": "Утром", "amount_text": "120 ₽"}, "self", "check_recent_payments",
        ),
        ("Симку потерял, заблокируйте номер", "number_lock", "lock", {}, "handoff", "offer_handoff"),
        ("Сайты через SIM открываются очень долго", "slow_internet", "diagnose", {}, "self", "read_internet_facts"),
        ("Подберите мне другой тариф", "change_tariff", "change", {}, "handoff", "offer_handoff"),
        ("Отключите Кино", "disable_service", "deactivate", {"service_text": "Кино"}, "self", "offer_service_change"),
        ("Роуминг в Грузии", "roaming", "lookup", {"country_text": "Грузии"}, "self", "search_kb"),
        (
            "Как включить режим модема на Samsung?", "device_settings", "guide",
            {"device_text": "Samsung"}, "self", "search_kb",
        ),
        ("Какого числа снимется плата в следующий раз?", "next_charge_date", "read", {}, "self", "read_billing_date"),
        ("Гиги ещё остались в пакете?", "package_status", "read", {}, "self", "read_package"),
        ("Добавьте 5 ГБ", "enable_service", "activate", {"service_text": "5 ГБ"}, "self", "offer_service_change"),
        ("Сколько денег сейчас на балансе?", "check_balance", "read", {}, "self", "read_balance"),
        ("Доброе утро", "unknown", "clarify", {}, "clarify", "ask"),
        ("Позовите человека, пожалуйста", "unknown", "escalate", {}, "handoff", "offer_handoff"),
        ("Разблокируйте мой номер", "number_lock", "unlock", {}, "handoff", "offer_handoff"),
        ("Снимите все подписки разом", "disable_service", "escalate", {}, "handoff", "offer_handoff"),
        ("Досрочно обновите мой текущий пакет", "package_status", "renew", {}, "handoff", "offer_handoff"),
        (
            "Поправил APN по инструкции, но это не помогло", "device_settings", "escalate",
            {}, "handoff", "offer_handoff",
        ),
    ],
)
def test_case_intents_return_the_expected_server_plan(text, intent, goal, slots, decision, next_step):
    route = run_turn(text, lambda _: model_response({"intent": intent, "goal": goal, "slots": slots}))

    assert (route.decision, route.next_step) == (decision, next_step)
    assert (route.requests[0].intent, route.requests[0].goal) == (intent, goal)


@pytest.mark.parametrize(
    ("text", "intent", "goal", "slots", "question"),
    [
        ("Со связью какая-то беда", "no_connection", "clarify", {}, "Что именно не работает"),
        ("Оплату так и не вижу", "payment_not_credited", "diagnose", {}, "Когда и на какую сумму"),
        (
            "В понедельник пополнил, а денег нет", "payment_not_credited", "diagnose",
            {"date_text": "В понедельник"}, "На какую сумму",
        ),
        (
            "Закинул 120 ₽, пополнение не видно", "payment_not_credited", "diagnose",
            {"amount_text": "120 ₽"}, "Когда вы пополнили",
        ),
        ("Хочу отключить подписку", "disable_service", "deactivate", {}, "Какую услугу"),
        ("Нужен дополнительный пакет", "enable_service", "activate", {}, "Какую услугу или пакет"),
        ("Что по роумингу за границей?", "roaming", "lookup", {}, "О какой стране"),
        ("Как настроить APN?", "device_settings", "guide", {}, "На каком устройстве"),
        ("Мои остатки по пакету", "package_status", "clarify", {}, "Что проверить в пакете"),
    ],
)
def test_clarification_keeps_the_recognized_intent(text, intent, goal, slots, question):
    route = run_turn(text, lambda _: model_response({"intent": intent, "goal": goal, "slots": slots}))

    assert (route.decision, route.next_step) == ("clarify", "ask")
    assert route.requests[0].intent == intent
    assert route.question is not None and route.question.startswith(question)


@pytest.mark.parametrize(
    ("text", "payload"),
    [
        ("Узнать тариф", {"intent": "check_tariff", "goal": "activate", "slots": {}}),
        ("Подключите Кино", {"intent": "enable_service", "goal": "activate", "slots": {"service_id": 1244}}),
        (
            "Подключите Кино",
            {"intent": "enable_service", "goal": "activate", "slots": {"service_text": "Кино"}, "confirmed": True},
        ),
        ("Подключите Кино", {"intent": "enable_service", "goal": "activate", "slots": {"service_text": "Музыка"}}),
        ("Баланс в Грузии", {"intent": "check_balance", "goal": "read", "slots": {"country_text": "Грузии"}}),
        ("Подключите, код из СМС: 222333", {"intent": "enable_service", "goal": "activate", "slots": {"service_text": "[скрыто]"}}),
    ],
)
def test_new_intents_reject_invalid_or_privileged_model_output(text, payload):
    route = run_turn(text, lambda _: model_response(payload))

    assert (route.decision, route.next_step, route.requests) == ("clarify", "ask", ())


def test_mixed_service_and_balance_require_clarification_before_any_plan():
    route = run_turn(
        "Добавьте 5 ГБ и проверьте деньги",
        lambda _: model_response(
            {"intent": "enable_service", "goal": "activate", "slots": {"service_text": "5 ГБ"}},
            {"intent": "check_balance", "goal": "read", "slots": {}},
        ),
    )

    assert (route.decision, route.next_step) == ("clarify", "ask")
    assert {request.intent for request in route.requests} == {"enable_service", "check_balance"}


@pytest.mark.parametrize(
    ("reply", "intent", "next_step"),
    [
        ("Деньги", "check_balance", "read_balance"),
        ("  ГИГАБАЙТЫ! ", "package_status", "read_package"),
    ],
)
def test_short_followup_resolves_the_previous_balance_or_data_question(reply, intent, next_step):
    first = run_turn(
        "Сколько осталось?",
        lambda _: model_response({"intent": "unknown", "goal": "clarify_balance_or_data", "slots": {}}),
    )
    assert first.question == "Деньги или гигабайты?"
    assert first.clarification == "balance_or_data"

    def forbidden(_):
        pytest.fail("A recognized short followup must not call the model")

    followup = run_turn(reply, forbidden, pending_clarification=first.clarification)

    assert (followup.decision, followup.next_step) == ("self", next_step)
    assert followup.requests[0].intent == intent
    assert followup.clarification is None


def test_without_pending_clarification_the_same_word_uses_the_model():
    calls = []

    def classify(request):
        calls.append(json.loads(request.content)["messages"][-1]["content"])
        return model_response({"intent": "unknown", "goal": "clarify", "slots": {}})

    route = run_turn("Деньги", classify)

    assert calls == ["Деньги"]
    assert (route.decision, route.next_step, route.clarification) == ("clarify", "ask", None)


@pytest.mark.parametrize("text", ["Интернет не работает", "Услуга Интернет не работает"])
def test_new_topic_after_clarification_uses_the_model(text):
    route = run_turn(
        text,
        lambda _: model_response({"intent": "internet_not_working", "goal": "diagnose", "slots": {}}),
        pending_clarification="balance_or_data",
    )

    assert route.next_step == "diagnose_internet"
    assert route.clarification is None


def test_unrelated_reply_uses_the_model_and_clears_the_previous_question():
    route = run_turn(
        "Объясни правила шахмат",
        lambda _: model_response({"intent": "unknown", "goal": "clarify", "slots": {}}),
        pending_clarification="balance_or_data",
    )
    assert (route.decision, route.next_step, route.clarification) == ("clarify", "ask", None)


def test_mixed_reply_does_not_use_the_short_balance_choice():
    route = run_turn(
        "Деньги и ещё интернет не работает",
        lambda _: model_response(
            {"intent": "check_balance", "goal": "read", "slots": {}},
            {"intent": "internet_not_working", "goal": "diagnose", "slots": {}},
        ),
        pending_clarification="balance_or_data",
    )
    assert (route.decision, route.next_step, route.clarification) == ("clarify", "ask", None)
    assert route.mixed_choices == ("Проверить баланс", "Проверить, почему пропал интернет")
