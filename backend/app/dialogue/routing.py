import re
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .clarification import ClarificationKind, resolve_clarification
from .intents import (
    ALLOWED_SLOTS, GENERAL_QUESTION, MODEL_INSTRUCTIONS, ROUTES, Decision, Goal, Intent, NextStep,
)

_PHONE_NUMBER = re.compile(r"(?<!\d)(?:\+?[78][\s().-]*)?(?:\d[ ().-]*){9}\d(?!\d)")
_SENSITIVE_VALUE = re.compile(
    r"\b(?:bearer\s+|(?:access_token|refresh_token|client_secret|verify_code)\s*[:=]\s*"
    r"|(?:смс|sms)[ -]*код\s*[:=]?\s*|код из (?:смс|sms)\s*[:=]?\s*)[^\s,;]+",
    re.IGNORECASE,
)


class RequestSlots(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    amount_text: str = Field(default="", max_length=80)
    date_text: str = Field(default="", max_length=80)
    service_text: str = Field(default="", max_length=120)
    country_text: str = Field(default="", max_length=80)
    device_text: str = Field(default="", max_length=80)


class ParsedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    intent: Intent
    goal: Goal
    slots: RequestSlots


class ParsedTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    requests: list[ParsedRequest] = Field(min_length=1, max_length=3)


@dataclass(frozen=True)
class DialogueRoute:
    decision: Decision
    next_step: NextStep
    requests: tuple[ParsedRequest, ...] = ()
    question: str | None = None
    clarification: ClarificationKind | None = None


def _route_for_request(request: ParsedRequest) -> DialogueRoute:
    route = ROUTES[request.intent, request.goal]
    missing_questions = [question for name, question in route.required_slots if not getattr(request.slots, name)]
    if missing_questions:
        question = missing_questions[0] if len(missing_questions) == 1 else route.question
        return DialogueRoute("clarify", "ask", (request,), question)

    question = route.question if route.decision == "clarify" else None
    clarification = "balance_or_data" if request.goal == "clarify_balance_or_data" else None
    return DialogueRoute(route.decision, route.next_step, (request,), question, clarification)


async def route_text(
    text: str,
    *,
    client: httpx.AsyncClient,
    model: str,
    pending_clarification: ClarificationKind | None = None,
) -> DialogueRoute:
    """Return a route, using pending clarification from the current server session."""
    fallback = DialogueRoute("clarify", "ask", question=GENERAL_QUESTION)
    text = text.strip()
    if not text or re.fullmatch(r"\d{4,8}", text):
        return fallback
    if _PHONE_NUMBER.search(text):
        return DialogueRoute(
            "clarify", "ask", question="Могу помочь по счёту, открытому в приложении. Что проверить?"
        )
    text = _SENSITIVE_VALUE.sub("", text).strip(" ,;\t\n")
    if not text:
        return fallback

    intent = resolve_clarification(text, pending_clarification)
    if intent is not None:
        return _route_for_request(ParsedRequest(intent=intent, goal="read", slots=RequestSlots()))

    try:
        response = await client.post(
            "chat/completions",
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": MODEL_INSTRUCTIONS},
                    {"role": "user", "content": text},
                ],
            },
        )
        response.raise_for_status()
        choice = response.json()["choices"][0]
        if not isinstance(choice, dict) or choice.get("finish_reason") not in (None, "stop"):
            return fallback
        content = choice["message"]["content"]
        parsed = ParsedTurn.model_validate_json(content)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return fallback

    requests = tuple(parsed.requests)
    for request in requests:
        if (request.intent, request.goal) not in ROUTES:
            return fallback
        slots = request.slots.model_dump(exclude_unset=True)
        if any(
            name not in ALLOWED_SLOTS.get(request.intent, ())
            or not value.strip() or "[скрыто]" in value or value not in text
            for name, value in slots.items()
        ):
            return fallback

    if len(requests) > 1:
        return DialogueRoute("clarify", "ask", requests, "Какой вопрос разобрать первым?")

    return _route_for_request(requests[0])
