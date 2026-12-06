import re
from typing import Literal

from .intents import Goal, Intent


ClarificationKind = Literal["balance_or_data", "internet_topic", "roaming_context"]

_BALANCE_OR_DATA: dict[str, Intent] = {
    "деньги": "check_balance",
    "баланс": "check_balance",
    "про деньги": "check_balance",
    "остаток денег": "check_balance",
    "гигабайты": "package_status",
    "гб": "package_status",
    "трафик": "package_status",
    "про гигабайты": "package_status",
    "остаток трафика": "package_status",
    "интернет": "package_status",
}
_INTERNET_TOPIC = {"интернет", "с интернетом", "про интернет", "инет", "с инетом", "про инет", "мобильный интернет"}
_INTERNET_ACTIONS: dict[str, tuple[Intent, Goal]] = {
    "не работает": ("internet_not_working", "diagnose"),
    "не грузит": ("internet_not_working", "diagnose"),
    "пропал": ("internet_not_working", "diagnose"),
    "остаток": ("package_status", "read"),
    "остаток пакета": ("package_status", "read"),
    "гигабайты": ("package_status", "read"),
    "сколько осталось": ("package_status", "read"),
}
_VAGUE_LOADING_FAILURE = re.compile(
    r"(?:(?:привет|здравствуйте)[, ]+)?(?:у нас |у меня )?"
    r"(?:(?:ничего|вообще|нихуя|ни хрена|нифига) )*не (?:грузит|грузится|загружается)"
)
_BEFORE_ACTION = re.compile(r"^(?:(?:ну|давай|давайте|пожалуйста)[, ]+)+")
_AFTER_ACTION = re.compile(
    r"[, ]+(?:давай|давайте|пожалуйста|я (?:же )?(?:сказал[аи]?|писал[аи]?)"
    r"(?: (?:выше|уже))?|как я (?:уже )?(?:сказал[аи]?|писал[аи]?))$"
)
_ORDINAL_REQUESTS = {
    "1": 0, "первый": 0, "первое": 0, "первый вопрос": 0,
    "2": 1, "второй": 1, "второе": 1, "второй вопрос": 1,
    "3": 2, "третий": 2, "третье": 2, "третий вопрос": 2,
}


def _normalize_reply(text: str) -> str:
    return " ".join(text.casefold().strip(" .?!,…\t\n").split())


def resolve_clarification(text: str, pending: ClarificationKind | None) -> tuple[Intent, Goal] | None:
    """Resolve a short topic or an answer to a question from this conversation."""
    reply = _normalize_reply(text)
    if pending == "balance_or_data" and reply in _BALANCE_OR_DATA:
        return _BALANCE_OR_DATA[reply], "read"
    if reply in _INTERNET_TOPIC:
        return "internet_not_working", "clarify"
    if pending == "internet_topic":
        answer = _AFTER_ACTION.sub("", _BEFORE_ACTION.sub("", reply))
        if answer in _INTERNET_ACTIONS:
            return _INTERNET_ACTIONS[answer]
    if _VAGUE_LOADING_FAILURE.fullmatch(reply):
        return "internet_not_working", "clarify"
    return None


def resolve_request_ordinal(text: str) -> int | None:
    """Resolve a short reply to an ordered list of requests."""
    return _ORDINAL_REQUESTS.get(_normalize_reply(text))
