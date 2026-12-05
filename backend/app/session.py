from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class DemoSession:
    subscriber: Literal["A", "B", "missing"]


# Public fixtures for the synthetic demo. Never use these tokens for the stand.
_DEMO_SESSIONS = {
    "demo-a": DemoSession("A"),
    "demo-b": DemoSession("B"),
    "demo-missing": DemoSession("missing"),
}


def resolve_demo_session(authorization: str | None) -> DemoSession | None:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() == "bearer":
        return _DEMO_SESSIONS.get(token)
    return None
