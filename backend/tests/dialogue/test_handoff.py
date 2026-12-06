from datetime import date

import pytest

from app.dialogue.charges import ChargeOperation, ChargePeriod, build_charge_reply
from app.dialogue.handoff import build_handoff_payload
from app.dialogue.routing import DialogueRoute, ParsedRequest, RequestSlots


@pytest.fixture
def refund_route():
    request = ParsedRequest(intent="dispute_charge", goal="refund", slots=RequestSlots())
    return DialogueRoute("handoff", "offer_handoff", (request,))


def test_refund_without_checks_builds_stand_payload(refund_route):
    payload = build_handoff_payload(
        refund_route, redacted_question="Верните деньги за подписку. Вы же уже нашли списание?"
    )

    assert payload == {
        "summary": "Абонент просит вернуть списание.",
        "question": "Верните деньги за подписку. Вы же уже нашли списание?",
        "checked": [],
        "intent": "dispute_charge",
    }


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ("matched", "В детализации найдена подходящая операция."),
        ("not_found", "В детализации за проверенный период подходящих операций не найдено."),
        ("ambiguous", "В детализации найдено несколько подходящих операций."),
        ("unavailable", "Пытались получить детализацию, данные недоступны."),
    ],
)
def test_payload_records_only_the_provided_detail_result(refund_route, result, expected):
    payload = build_handoff_payload(refund_route, detalization_result=result)

    assert payload["checked"] == [expected]
    assert payload["question"] is None


def test_question_masks_phone_and_labelled_code(refund_route):
    payload = build_handoff_payload(
        refund_route,
        redacted_question="Верните списание. Номер +7 (900) 000-00-01, код из СМС: 123456.",
    )

    assert payload["question"] == "Верните списание. Номер [скрыто], [скрыто]"
    assert payload["summary"] == "Абонент просит вернуть списание."


def test_question_respects_stand_length_limit(refund_route):
    payload = build_handoff_payload(refund_route, redacted_question="я" * 2001)

    assert payload["question"] == "я" * 2000


def test_clarification_does_not_build_a_handoff():
    route = DialogueRoute("clarify", "ask", question="Деньги или гигабайты?")

    with pytest.raises(ValueError, match="requires a single selected request"):
        build_handoff_payload(route)


def test_non_refund_handoff_names_the_topic_and_uses_no_unverified_checks():
    request = ParsedRequest(intent="change_tariff", goal="change", slots=RequestSlots())
    route = DialogueRoute("handoff", "offer_handoff", (request,))

    payload = build_handoff_payload(route, redacted_question="Хочу сменить тариф. Код из СМС: 123456")

    assert payload == {
        "summary": "Тема обращения — смена тарифа.",
        "question": "Хочу сменить тариф. [скрыто]",
        "checked": [],
        "intent": "change_tariff",
    }
    with pytest.raises(ValueError, match="Only a refund"):
        build_handoff_payload(route, detalization_result="matched")


def test_handoff_cannot_be_built_for_a_reading_intent():
    request = ParsedRequest(intent="check_balance", goal="read", slots=RequestSlots())
    route = DialogueRoute("handoff", "offer_handoff", (request,))

    with pytest.raises(ValueError, match="not an operator handoff"):
        build_handoff_payload(route)


def test_refund_uses_only_the_matched_charge_facts(refund_route):
    day = date(2026, 12, 4)
    operation = ChargeOperation(
        id="synthetic-debit", occurred_on=day, amount_kopecks=7900, description="подписка Кино"
    )
    chosen = build_charge_reply(ChargePeriod(day, day), [operation], selected_id="synthetic-debit")
    assert chosen.operation is not None

    payload = build_handoff_payload(
        refund_route, redacted_question="Верните 100 рублей за подписку", verified_charge=chosen.operation,
    )

    assert payload["checked"] == ["04.12.2026 списано 79,00 ₽. Назначение операции — подписка Кино."]
    assert "100" not in payload["summary"]
    with pytest.raises(ValueError, match="verified charge requires a matching"):
        build_handoff_payload(refund_route, detalization_result="not_found", verified_charge=chosen.operation)
