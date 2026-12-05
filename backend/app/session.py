from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class DemoSession:
    subscriber: Literal[
        "A", "B", "missing", "diag-status-3", "diag-balance-310", "diag-status-null",
        "package-positive", "package-zero",
        "charge", "charge-empty", "charge-error", "handoff-rejected", "handoff-timeout",
    ]


# Public fixtures for the synthetic demo. Never use these tokens for the stand.
_DEMO_SESSIONS = {
    "demo-a": DemoSession("A"),
    "demo-b": DemoSession("B"),
    "demo-missing": DemoSession("missing"),
    "demo-package-positive": DemoSession("package-positive"),
    "demo-package-zero": DemoSession("package-zero"),
    "demo-charge": DemoSession("charge"),
    "demo-charge-empty": DemoSession("charge-empty"),
    "demo-charge-error": DemoSession("charge-error"),
    "demo-handoff-accepted": DemoSession("charge"),
    "demo-handoff-rejected": DemoSession("handoff-rejected"),
    "demo-handoff-timeout": DemoSession("handoff-timeout"),
    "demo-diag-status-3": DemoSession("diag-status-3"),
    "demo-diag-balance-310": DemoSession("diag-balance-310"),
    "demo-diag-status-null": DemoSession("diag-status-null"),
}


def resolve_demo_session(authorization: str | None) -> DemoSession | None:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() == "bearer":
        return _DEMO_SESSIONS.get(token)
    return None
