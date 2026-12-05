import pytest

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
