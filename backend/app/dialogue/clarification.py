from typing import Literal

from .intents import Intent


ClarificationKind = Literal["balance_or_data"]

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


def resolve_clarification(text: str, pending: ClarificationKind | None) -> Intent | None:
    """Resolve short answers to a pending question provided by the server."""
    if pending != "balance_or_data":
        return None
    reply = " ".join(text.casefold().strip(" .?!,…\t\n").split())
    return _BALANCE_OR_DATA.get(reply)
