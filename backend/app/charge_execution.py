"""Session-bound synthetic HTTP execution for the draft charge/handoff contract."""

import hashlib
import json
import logging
from collections import OrderedDict
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic
from uuid import uuid4

from . import operations as service_operations
from .billing import charge_simulator, stand
from .contracts import ChargeChoice, ChargeEvent, ChargeState, ErrorEvent, HandoffEvent, HandoffState, ProgressEvent
from .dialogue.charges import ChargeOperation, ChargePeriod, build_charge_reply, resolve_charge_period
from .dialogue.handoff import build_handoff_payload


audit = logging.getLogger("uvicorn.error").getChild("enigma.execution")
_STALE = "Этот список списаний уже устарел. Запросите списания за нужный период ещё раз."


def encode(event):
    return event.model_dump_json(exclude_none=True) + "\n"


def deactivation_cards(session, key, operation):
    if not isinstance(session, stand.StandSession) or operation is None or operation.service_id is None:
        return []
    offer = service_operations.offer(session, key, operation.service_id, "deactivate")
    return [offer] if offer is not None else []


@dataclass(frozen=True)
class _Context:
    subject: str
    generation: int
    expires: float
    date_text: str | None = None
    amount_text: str | None = None
    period: ChargePeriod | None = None
    pending: str | None = None
    choice_set_id: str | None = None
    operation_ids: tuple[str, ...] = ()
    selected: ChargeOperation | None = None


class ChargeExecution:
    def __init__(self, *, clock=monotonic, ttl=300, capacity=1024):
        self._clock, self._ttl, self._capacity = clock, ttl, capacity
        self._contexts: OrderedDict[str, _Context] = OrderedDict()
        self._turns = OrderedDict()
        self._deliveries = {}
        self._generation = 0
        self._lock = Lock()

    def _peek(self, key, subject):
        context = self._contexts.get(key)
        if context and (context.subject != subject or context.expires <= self._clock()):
            del self._contexts[key]
            return None
        return context

    def verified_charge(self, key, subject):
        with self._lock:
            context = self._peek(key, subject)
            return context.selected if context else None

    def begin_turn(self, key, subject):
        with self._lock:
            self._generation += 1
            self._turns.pop(key, None)
            self._turns[key] = (subject, self._generation)
            while len(self._turns) > self._capacity:
                expired, _ = self._turns.popitem(last=False)
                self._contexts.pop(expired, None)
            return self._generation

    def clear(self, key, subject, generation):
        with self._lock:
            if self._turns.get(key) == (subject, generation):
                self._contexts.pop(key, None)

    def _begin(self, key, subject, generation, date_text, amount_text):
        with self._lock:
            if self._turns.get(key) != (subject, generation):
                return None
            for expired in [k for k, c in self._contexts.items() if c.expires <= self._clock()]:
                del self._contexts[expired]
            context = _Context(subject, generation, self._clock() + self._ttl,
                               date_text=date_text, amount_text=amount_text)
            self._contexts.pop(key, None)
            self._contexts[key] = context
            while len(self._contexts) > self._capacity:
                self._contexts.popitem(last=False)
            return context

    def _remember(self, key, context):
        with self._lock:
            current = self._peek(key, context.subject)
            if (current and current.generation == context.generation
                    and self._turns.get(key) == (context.subject, context.generation)):
                self._contexts[key] = context
                return True
            return False

    def followup(self, key, subject, text, *, today=charge_simulator.TODAY):
        """Only literal parameter answers bypass routing; new topics use the model."""
        with self._lock:
            context = self._peek(key, subject)
        if not context or not context.pending or len(text) > 80:
            return None
        if context.pending == "clarify_period" and resolve_charge_period(text, today=today):
            return text, context.amount_text
        if context.pending == "clarify_amount" and context.period:
            if build_charge_reply(context.period, (), amount_text=text).status != "clarify_amount":
                return context.date_text, text
        return None

    def _invalid(self, turn_id, seq=2, *, mode="simulator"):
        return encode(ChargeEvent(mode=mode, turn_id=turn_id, seq=seq, decision="clarify", message=_STALE,
                                  charge=ChargeState(status="invalid_selection")))

    async def find(self, key, session, turn_id, generation, date_text=None, amount_text=None):
        mode = "stand" if isinstance(session, stand.StandSession) else "simulator"
        context = self._begin(key, session.subscriber, generation, date_text, amount_text)
        if context is None:
            yield self._invalid(turn_id, mode=mode)
            return
        yield encode(ProgressEvent(turn_id=turn_id, seq=2, message="Проверяю списания…"))
        try:
            today, operations = await (stand.read_detail(session) if isinstance(session, stand.StandSession)
                                       else charge_simulator.read_detail(session))
        except Exception:
            audit.info("mode=%s event=charge_read_failed turn_id=%s", mode, turn_id)
            yield encode(ErrorEvent(turn_id=turn_id, seq=3, code="charge_read_failed",
                                    message="Не удалось получить детализацию. Попробуйте позже."))
            return
        period = resolve_charge_period(date_text, today=today)
        reply = build_charge_reply(period, operations, amount_text=amount_text)
        choice_id = uuid4().hex if reply.status == "choose_operation" else None
        updated = replace(context, period=period, pending=reply.status if reply.status.startswith("clarify_") else None,
                          choice_set_id=choice_id, operation_ids=tuple(c.id for c in reply.choices), selected=reply.operation)
        if not self._remember(key, updated):
            yield self._invalid(turn_id, 3, mode=mode)
            return
        choices = [ChargeChoice(id=c.id, occurred_on=c.occurred_on, amount_kopecks=c.amount_kopecks,
                                description=c.description) for c in reply.choices]
        audit.info("mode=%s event=charge_read turn_id=%s status=%s", mode, turn_id, reply.status)
        yield encode(ChargeEvent(mode="stand" if isinstance(session, stand.StandSession) else "simulator", turn_id=turn_id, seq=3,
                                 decision="clarify" if reply.status.startswith("clarify_") or choice_id else "self",
                                 message=reply.message, cards=deactivation_cards(session, key, reply.operation),
                                 charge=ChargeState(status=reply.status,
                                 choice_set_id=choice_id, choices=choices)))

    async def select(self, key, session, turn_id, generation, selection):
        mode = "stand" if isinstance(session, stand.StandSession) else "simulator"
        with self._lock:
            context = self._peek(key, session.subscriber)
            valid = (context and context.choice_set_id == selection.choice_set_id
                     and selection.operation_id in context.operation_ids
                     and self._turns.get(key) == (session.subscriber, generation))
            if valid:
                context = replace(context, generation=generation, choice_set_id=None,
                                  operation_ids=(), selected=None)
                self._contexts[key] = context
        if not valid:
            audit.info("mode=%s event=charge_selection_rejected turn_id=%s", mode, turn_id)
            yield self._invalid(turn_id, mode=mode)
            return
        # Consume the pair before any await. A duplicate cannot start a second read.
        yield encode(ProgressEvent(turn_id=turn_id, seq=2, message="Проверяю выбранное списание…"))
        try:
            _, operations = await (stand.read_detail(session) if isinstance(session, stand.StandSession)
                                   else charge_simulator.read_detail(session))
        except Exception:
            yield encode(ErrorEvent(turn_id=turn_id, seq=3, code="charge_read_failed",
                                    message="Не удалось получить детализацию. Запросите список заново."))
            return
        reply = build_charge_reply(context.period, operations, amount_text=context.amount_text,
                                   selected_id=selection.operation_id)
        if reply.status != "matched" or not self._remember(key, replace(context, selected=reply.operation)):
            yield self._invalid(turn_id, 3, mode=mode)
            return
        audit.info("mode=%s event=charge_selection_matched turn_id=%s", mode, turn_id)
        yield encode(ChargeEvent(mode="stand" if isinstance(session, stand.StandSession) else "simulator", turn_id=turn_id, seq=3, decision="self", message=reply.message,
                                 cards=deactivation_cards(session, key, reply.operation),
                                 charge=ChargeState(status="matched")))

    async def handoff(self, key, session, turn_id, generation, route, text):
        with self._lock:
            context = self._peek(key, session.subscriber)
        verified = context.selected if context else None
        slots = route.requests[0].slots
        if verified:
            period = resolve_charge_period(slots.date_text, today=charge_simulator.TODAY) if slots.date_text else context.period
            check = build_charge_reply(period, (verified,), amount_text=slots.amount_text or None)
            verified = check.operation
        payload = build_handoff_payload(route, redacted_question=text, verified_charge=verified)
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        delivery_key = key, session.subscriber, digest
        with self._lock:
            current_turn = self._turns.get(key) == (session.subscriber, generation)
            receipt = self._deliveries.get(delivery_key)
            started = receipt is None
            full = started and len(self._deliveries) >= self._capacity
            if current_turn and started and not full:
                # Keep an uncertain receipt before the attempt; cancellation cannot permit a replay.
                self._deliveries[delivery_key] = HandoffState(status="unknown")
        if not current_turn:
            yield encode(ErrorEvent(turn_id=turn_id, seq=2, code="turn_superseded",
                                    message="Запрос уже заменён новым ходом."))
            return
        if full:
            yield encode(ErrorEvent(turn_id=turn_id, seq=2, code="handoff_unavailable",
                                    message="Передача временно недоступна."))
            return
        yield encode(ProgressEvent(turn_id=turn_id, seq=2, message="Передаём учебное обращение…"))
        if started:
            audit.info("mode=simulator event=handoff_attempt turn_id=%s", turn_id)
            try:
                receipt = await charge_simulator.deliver(session, payload)
            except Exception:
                receipt = HandoffState(status="unknown")
            with self._lock:
                self._deliveries[delivery_key] = receipt
        else:
            audit.info("mode=simulator event=handoff_replay turn_id=%s", turn_id)
        audit.info("mode=simulator event=handoff_result turn_id=%s status=%s", turn_id, receipt.status)
        message = {
            "accepted": "Учебное обращение передано оператору в имитаторе.",
            "rejected": "Имитатор отказал в передаче обращения.",
            "unknown": "Передача учебного обращения не подтверждена.",
        }[receipt.status]
        yield encode(HandoffEvent(turn_id=turn_id, seq=3, decision="handoff", message=message, handoff=receipt))
