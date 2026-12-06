from typing import Literal, TypedDict

from .charges import ChargeOperation, describe_charge
from .intents import ROUTES
from .privacy import PHONE_NUMBER, redact_sensitive_values
from .routing import DialogueRoute


DetalizationResult = Literal["matched", "not_found", "ambiguous", "unavailable"]


class HandoffPayload(TypedDict):
    summary: str
    question: str | None
    checked: list[str]
    intent: str


_DETALIZATION_NOTES: dict[DetalizationResult, str] = {
    "matched": "В детализации найдена подходящая операция.",
    "not_found": "В детализации за проверенный период подходящих операций не найдено.",
    "ambiguous": "В детализации найдено несколько подходящих операций.",
    "unavailable": "Пытались получить детализацию, данные недоступны.",
}
_QUESTION_LIMIT = 2000


def build_handoff_payload(
    route: DialogueRoute,
    *,
    redacted_question: str | None = None,
    detalization_result: DetalizationResult | None = None,
    verified_charge: ChargeOperation | None = None,
) -> HandoffPayload:
    """Prepare an operator handoff from the route and the server's recorded checks.

    Use a question with personal details removed, or omit it if unavailable.
    Pass a detail result only after the server attempted that check. Use a
    verified charge only after the server matched it in the current session.
    """
    if route.decision != "handoff" or route.next_step != "offer_handoff" or len(route.requests) != 1:
        raise ValueError("An operator handoff requires a single selected request")

    [request] = route.requests
    spec = ROUTES.get((request.intent, request.goal))
    if spec is None or spec.decision != "handoff" or spec.next_step != "offer_handoff":
        raise ValueError("The selected request is not an operator handoff")
    refund = (request.intent, request.goal) == ("dispute_charge", "refund")
    if not refund and (detalization_result is not None or verified_charge is not None):
        raise ValueError("Only a refund handoff can include detail checks")

    if verified_charge is not None:
        if detalization_result not in (None, "matched"):
            raise ValueError("A verified charge requires a matching detail result")
        checked = [describe_charge(verified_charge)]
    elif detalization_result is not None:
        checked = [_DETALIZATION_NOTES[detalization_result]]
    else:
        checked = []

    question = redact_sensitive_values(redacted_question or "")
    question = PHONE_NUMBER.sub("[скрыто]", question).strip()[:_QUESTION_LIMIT]
    topic = spec.choice_label[0].lower() + spec.choice_label[1:]
    return {
        "summary": "Абонент просит вернуть списание." if refund else f"Тема обращения — {topic}.",
        "question": question or None,
        "checked": checked,
        "intent": request.intent,
    }
