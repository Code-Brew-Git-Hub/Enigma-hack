from typing import Literal

from .intents import Intent


ClarificationKind = Literal["balance_or_data", "roaming_context"]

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
}
_ORDINAL_REQUESTS = {
    "1": 0, "первый": 0, "первое": 0, "первый вопрос": 0,
    "2": 1, "второй": 1, "второе": 1, "второй вопрос": 1,
    "3": 2, "третий": 2, "третье": 2, "третий вопрос": 2,
}


def _normalize_reply(text: str) -> str:
    return " ".join(text.casefold().strip(" .?!,…\t\n").split())


def resolve_clarification(text: str, pending: ClarificationKind | None) -> Intent | None:
    """Resolve short answers to a pending question provided by the server."""
    if pending != "balance_or_data":
        return None
    return _BALANCE_OR_DATA.get(_normalize_reply(text))


def resolve_request_ordinal(text: str) -> int | None:
    """Resolve a short reply to an ordered list of requests."""
    return _ORDINAL_REQUESTS.get(_normalize_reply(text))
