"""Short-lived clarification state for a single server process.

Only a token fingerprint, a verified subject and validated clarification context are kept.
Turn generations prevent a late routing result from restoring obsolete state.
"""

import hashlib
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from .dialogue.clarification import ClarificationKind
from .dialogue.routing import ParsedRequest


@dataclass(frozen=True)
class _State:
    subject: str
    generation: int
    expires: float
    pending: ClarificationKind | None = None
    mixed_requests: tuple[ParsedRequest, ...] = ()


def session_fingerprint(authorization: str, mode: str) -> str:
    # Called only after authorization succeeds. Do not retain or log the token.
    token = authorization.partition(" ")[2]
    return hashlib.sha256((mode + "\0" + token).encode()).hexdigest()


class DialogueStateStore:
    def __init__(self, *, ttl_seconds=300, max_sessions=1024, clock=monotonic):
        self._ttl = ttl_seconds
        self._limit = max_sessions
        self._clock = clock
        self._states: OrderedDict[str, _State] = OrderedDict()
        self._generation = 0
        self._lock = Lock()

    def begin(self, key: str, subject: str) -> tuple[int, ClarificationKind | None, tuple[ParsedRequest, ...]]:
        """Consume the previous question once, before routing the new turn."""
        with self._lock:
            now = self._clock()
            for expired in [k for k, state in self._states.items() if state.expires <= now]:
                del self._states[expired]
            previous = self._states.pop(key, None)
            pending = previous.pending if previous and previous.subject == subject else None
            mixed = previous.mixed_requests if previous and previous.subject == subject else ()
            self._generation += 1
            generation = self._generation
            self._states[key] = _State(subject, generation, now + self._ttl)
            while len(self._states) > self._limit:
                self._states.popitem(last=False)
            return generation, pending, tuple(request.model_copy(deep=True) for request in mixed)

    def remember(self, key: str, generation: int, pending: ClarificationKind | None,
                 mixed_requests: tuple[ParsedRequest, ...] = ()) -> None:
        with self._lock:
            current = self._states.get(key)
            if current and current.generation == generation and current.expires > self._clock():
                # Keep the displayed ordering; callers cannot mutate saved parameters.
                mixed = tuple(request.model_copy(deep=True) for request in mixed_requests) if pending is None else ()
                self._states[key] = _State(current.subject, generation, current.expires, pending, mixed)
