import re
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .clarification import ClarificationKind, resolve_clarification, resolve_request_ordinal
from .intents import (
    ALLOWED_SLOTS, GENERAL_QUESTION, MODEL_INSTRUCTIONS, ROUTES, Decision, Goal, Intent, NextStep,
)
from .privacy import PHONE_NUMBER, redact_sensitive_values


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
    mixed_choices: tuple[str, ...] = ()

    @property
    def mixed_choice_question(self) -> str | None:
        """A numbered prompt for callers that retain the pending requests."""
        if not self.mixed_choices:
            return None
        choices = "\n".join(f"{number}. {label}" for number, label in enumerate(self.mixed_choices, start=1))
        return f"{self.question} Ответьте номером.\n{choices}"


def _route_for_request(request: ParsedRequest) -> DialogueRoute:
    route = ROUTES[request.intent, request.goal]
    missing_questions = [question for name, question in route.required_slots if not getattr(request.slots, name)]
    if missing_questions:
        question = missing_questions[0] if len(missing_questions) == 1 else route.question
        return DialogueRoute("clarify", "ask", (request,), question)

    question = route.question if route.decision == "clarify" else None
    clarification = "balance_or_data" if request.goal == "clarify_balance_or_data" else None
    return DialogueRoute(route.decision, route.next_step, (request,), question, clarification)


def _ask_which_request(requests: tuple[ParsedRequest, ...]) -> DialogueRoute:
    labels = tuple(ROUTES[request.intent, request.goal].choice_label for request in requests)
    if len(set(labels)) != len(labels):
        question = "Здесь несколько похожих вопросов. Напишите отдельным сообщением тот, с которого хотите начать."
        return DialogueRoute("clarify", "ask", requests, question)

    return DialogueRoute("clarify", "ask", requests, "Какой вопрос разобрать первым?", mixed_choices=labels)


async def route_text(
    text: str,
    *,
    client: httpx.AsyncClient,
    model: str,
    pending_clarification: ClarificationKind | None = None,
    pending_mixed_requests: tuple[ParsedRequest, ...] = (),
) -> DialogueRoute:
    """Route a turn with context supplied by the current verified server session.

    Pending mixed requests must come from the previous validated route when
    it offered mixed choices. The subscriber sees them in that same order.
    """
    fallback = DialogueRoute("clarify", "ask", question=GENERAL_QUESTION)
    text = text.strip()
    if not text or re.fullmatch(r"\d{4,8}", text):
        return fallback
    if PHONE_NUMBER.search(text):
        return DialogueRoute(
            "clarify", "ask", question="Могу помочь по счёту, открытому в приложении. Что проверить?"
        )
    text = redact_sensitive_values(text, replacement="").strip(" ,;\t\n")
    if not text:
        return fallback

    intent = resolve_clarification(text, pending_clarification)
    if intent is not None:
        return _route_for_request(ParsedRequest(intent=intent, goal="read", slots=RequestSlots()))

    if pending_clarification is None and len(pending_mixed_requests) > 1:
        index = resolve_request_ordinal(text)
        if index is not None:
            prompt = _ask_which_request(pending_mixed_requests)
            if index < len(prompt.mixed_choices):
                return _route_for_request(pending_mixed_requests[index])
            return prompt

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
        return _ask_which_request(requests)

    return _route_for_request(requests[0])
