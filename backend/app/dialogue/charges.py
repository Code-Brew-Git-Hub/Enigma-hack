import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .privacy import PHONE_NUMBER, redact_sensitive_values


_DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})"
_RANGE = re.compile(rf"с ({_DATE}) (?:по|до) ({_DATE})(?: включительно)?")
_AMOUNT = re.compile(
    r"[-−]?(?P<rubles>\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[,.](?P<kopecks>\d{1,2}))?"
    r"\s*(?:₽|р\.?|руб\.?|рубль|рубля|рублей)?",
    re.IGNORECASE,
)
_RELATIVE_DAYS = {"сегодня": 0, "вчера": 1, "позавчера": 2}
_RELATIVE_DAY_ADJECTIVE = re.compile(
    r"(сегодня|вчера|позавчера)шн(?:ий|яя|ее|ие|его|ей|их|ему|им|ими|ем|юю)"
)

ChargeStatus = Literal[
    "clarify_period", "clarify_amount", "choose_operation", "invalid_selection", "matched",
    "empty_period", "not_found", "unavailable",
]


@dataclass(frozen=True)
class ChargePeriod:
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise ValueError("Charge period starts after it ends")


class ChargeOperation(BaseModel):
    """One verified debit normalized by the billing adapter for the current subscriber."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=160)
    occurred_on: date
    amount_kopecks: int = Field(gt=0)
    description: str = Field(min_length=1, max_length=500)
    service_name: str | None = Field(default=None, min_length=1, max_length=200)
    service_id: int | None = Field(default=None, gt=0)

    @field_validator("description", "service_name")
    @classmethod
    def clean_display_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return PHONE_NUMBER.sub("[скрыто]", redact_sensitive_values(value))


@dataclass(frozen=True)
class ChargeReply:
    status: ChargeStatus
    message: str
    operation: ChargeOperation | None = None
    choices: tuple[ChargeOperation, ...] = ()


def _calendar_date(text: str) -> date:
    if "." in text:
        day, month, year = map(int, text.split("."))
        return date(year, month, day)
    return date.fromisoformat(text)


def resolve_charge_period(date_text: str | None, *, today: date) -> ChargePeriod | None:
    """Resolve an inclusive period using the calendar day supplied by billing."""
    text = " ".join((date_text or "").casefold().split()).removeprefix("за ")
    if relative := _RELATIVE_DAY_ADJECTIVE.fullmatch(text):
        text = relative[1]
    if text in _RELATIVE_DAYS:
        day = today - timedelta(days=_RELATIVE_DAYS[text])
        return ChargePeriod(day, day)

    try:
        if match := _RANGE.fullmatch(text):
            start, end = map(_calendar_date, match.groups())
        elif re.fullmatch(_DATE, text):
            start = end = _calendar_date(text)
        else:
            return None
    except ValueError:
        return None

    if start <= end <= today:
        return ChargePeriod(start, end)
    return None


def _search_amount(text: str) -> int | None:
    match = _AMOUNT.fullmatch(text.strip())
    if not match:
        return None
    rubles = int("".join(match["rubles"].split()))
    kopecks = int((match["kopecks"] or "").ljust(2, "0"))
    return rubles * 100 + kopecks or None


def describe_charge(operation: ChargeOperation) -> str:
    rubles, kopecks = divmod(operation.amount_kopecks, 100)
    return (
        f"{operation.occurred_on:%d.%m.%Y} списано {rubles},{kopecks:02d} ₽. "
        f"Назначение операции — {operation.description}."
    )


def build_charge_reply(
    period: ChargePeriod | None,
    operations: Sequence[ChargeOperation] | None,
    *,
    amount_text: str | None = None,
    selected_id: str | None = None,
) -> ChargeReply:
    """Use a successful read (including an empty sequence), or None for a failed read."""
    if period is None:
        return ChargeReply("clarify_period", "За какую дату или период проверить списания?")

    amount = _search_amount(amount_text) if amount_text else None
    if amount_text and amount is None:
        return ChargeReply("clarify_amount", "Какую сумму списания проверить? Укажите её цифрами в рублях.")
    if operations is None:
        return ChargeReply("unavailable", "Не удалось получить детализацию. Попробуйте позже или обратитесь к оператору.")

    in_period = [operation for operation in operations if period.start <= operation.occurred_on <= period.end]
    matching = [operation for operation in in_period if amount is None or operation.amount_kopecks == amount]
    choices = tuple(sorted(matching, key=lambda operation: (operation.occurred_on, operation.id), reverse=True))
    if selected_id is not None:
        selected = [operation for operation in choices if operation.id == selected_id]
        if len(selected) != 1:
            return ChargeReply(
                "invalid_selection",
                "Этот список списаний уже устарел. Запросите списания за нужный период ещё раз.",
                choices=choices,
            )
        [operation] = selected
    elif not in_period:
        return ChargeReply("empty_period", "В детализации за этот период списаний нет.")
    elif not choices:
        return ChargeReply("not_found", "За этот период не нашёл списания на указанную сумму.")
    elif len(choices) > 1:
        return ChargeReply("choose_operation", "Нашёл несколько списаний. Какое объяснить?", choices=choices)
    else:
        [operation] = choices

    return ChargeReply("matched", describe_charge(operation), operation=operation)
