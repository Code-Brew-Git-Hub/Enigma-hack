import asyncio
import logging
import os
from time import perf_counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .billing.simulator import read_balance, read_snapshot
from .billing import stand
from .charge_execution import ChargeExecution
from .contracts import (
    AcceptedEvent,
    BalanceCard,
    BillingSnapshot,
    ChatRequest,
    DiagnosisEvent,
    ErrorDetail,
    ErrorEvent,
    ErrorResponse,
    PackageCard,
    ProgressEvent,
    ResultEvent,
)
from .diagnosis_card import build_diagnosis_card
from .dialogue.routing import route_text
from .dialogue.clarification import resolve_clarification, resolve_request_ordinal
from .dialogue_state import DialogueStateStore, session_fingerprint
from .model_client import ModelConnection, model_connection
from .rules.internet import diagnose_internet
from .session import DemoSession, resolve_demo_session

@asynccontextmanager
async def lifespan(application):
    application.state.dialogue_states = DialogueStateStore()
    application.state.charge_execution = ChargeExecution()
    application.state.stand_connection = None
    if os.getenv("BILLING_MODE", "simulator") == "stand":
        async with stand.client() as connection:
            application.state.stand_connection = connection
            try:
                yield
            finally:
                application.state.stand_connection = None
    else:
        yield


app = FastAPI(title="EnigmaHack — сервер поддержки", lifespan=lifespan)
app.state.dialogue_states = DialogueStateStore()
app.state.charge_execution = ChargeExecution()
audit = logging.getLogger("uvicorn.error").getChild("enigma.billing")

async def stream_chat(
    text: str | None, session: DemoSession | stand.StandSession, *, turn_id=None,
    dialogue_states: DialogueStateStore | None = None, session_key: str | None = None,
    charge_selection=None, charge_execution: ChargeExecution | None = None,
) -> AsyncIterator[str]:
    turn_id = turn_id or uuid4()
    mode = "stand" if isinstance(session, stand.StandSession) else "simulator"
    yield AcceptedEvent(turn_id=turn_id, seq=1).model_dump_json() + "\n"

    execution = charge_execution or ChargeExecution()
    session_key = session_key or uuid4().hex
    execution_turn = execution.begin_turn(session_key, session.subscriber)

    generation, pending, pending_mixed = (None, None, ())
    if dialogue_states is not None and session_key is not None:
        generation, pending, pending_mixed = dialogue_states.begin(session_key, session.subscriber)

    if charge_selection is not None:
        if isinstance(session, stand.StandSession):
            yield ErrorEvent(turn_id=turn_id, seq=2, code="charge_read_failed",
                             message="Выбор списания на стенде пока недоступен.").model_dump_json() + "\n"
        else:
            async for event in execution.select(session_key, session, turn_id, execution_turn, charge_selection):
                yield event
        return

    assert text is not None
    followup = execution.followup(session_key, session.subscriber, text) if mode == "simulator" else None
    if followup:
        async for event in execution.find(session_key, session, turn_id, execution_turn, *followup):
            yield event
        return

    try:
        # A known short answer needs neither provider configuration nor credentials.
        model = (
            ModelConnection(httpx.AsyncClient(), "", "clarification")
            if (resolve_clarification(text, pending) is not None
                or (pending is None and pending_mixed and resolve_request_ordinal(text) is not None))
            else model_connection()
        )
    except (ValueError, httpx.InvalidURL):
        execution.clear(session_key, session.subscriber, execution_turn)
        error = ErrorEvent(
            turn_id=turn_id,
            seq=2,
            code="routing_unavailable",
            message="Не удалось настроить разбор запроса. Попробуйте позже.",
        )
        yield error.model_dump_json() + "\n"
        return

    routing_started = perf_counter()
    async with model.client as client:
        route = await route_text(text, client=client, model=model.name, pending_clarification=pending,
                                 pending_mixed_requests=pending_mixed)
    if dialogue_states is not None and session_key is not None:
        dialogue_states.remember(session_key, generation, route.clarification,
                                 route.requests if route.mixed_choices else ())
    audit.info("mode=%s event=clarification_updated turn_id=%s pending=%s mixed_count=%s",
               mode, turn_id, route.clarification or "none", len(route.mixed_choices))
    audit.info("mode=%s event=routing_finished turn_id=%s duration_ms=%.3f routing=%s",
               mode, turn_id, (perf_counter() - routing_started) * 1000, model.source)
    if model.metrics is not None:
        usage = model.metrics.get("usage", {})
        audit.info("mode=%s event=model_usage turn_id=%s routing=%s model_calls=%s prompt_tokens=%s completion_tokens=%s",
                   mode, turn_id, model.source, model.metrics.get("chat_calls"),
                   usage.get("prompt_tokens"), usage.get("completion_tokens"))

    finding_charge = route.decision == "self" and route.next_step == "find_charge"
    refund_handoff = (route.decision == "handoff" and route.next_step == "offer_handoff"
                      and len(route.requests) == 1
                      and (route.requests[0].intent, route.requests[0].goal) == ("dispute_charge", "refund"))
    if finding_charge:
        if mode == "stand":
            yield ErrorEvent(turn_id=turn_id, seq=2, code="charge_read_failed",
                             message="Детализация стенда пока недоступна.").model_dump_json() + "\n"
        else:
            slots = route.requests[0].slots
            async for event in execution.find(session_key, session, turn_id, execution_turn,
                                               slots.date_text or None, slots.amount_text or None):
                yield event
        return
    if refund_handoff and mode == "simulator":
        async for event in execution.handoff(session_key, session, turn_id, execution_turn, route, text):
            yield event
        return
    execution.clear(session_key, session.subscriber, execution_turn)

    if route.decision != "self" or route.next_step not in ("read_balance", "diagnose_internet", "read_package"):
        if route.decision == "clarify":
            decision = "clarify"
            message = route.mixed_choice_question or route.question
        else:
            decision = "handoff"
            message = "Этот вопрос пока не могу решить в чате."
        result = ResultEvent(turn_id=turn_id, seq=2, decision=decision, message=message)
        yield result.model_dump_json(exclude_none=True) + "\n"
        return

    diagnosing = route.next_step == "diagnose_internet"
    reading_package = route.next_step == "read_package"
    async def read_data():
        if isinstance(session, stand.StandSession):
            if reading_package:
                # The adapter's SI conversion is sufficient for diagnostic zero/positive
                # checks, but source units and package selection are not yet approved
                # for displaying an exact remainder. Do not expose that assumption.
                return None
            return session.snapshot if diagnosing else session.snapshot.balance_kopecks
        if reading_package:
            return (await read_snapshot(session)).remaining_internet_bytes
        return await (read_snapshot(session) if diagnosing else read_balance(session))

    reading = asyncio.create_task(read_data())
    try:
        message = "Проверяю данные счёта…" if diagnosing else "Проверяю баланс…"
        if reading_package:
            message = "Проверяю остаток интернет-пакета…"
        if mode == "stand":
            message = "Данные получены. Проверяю результат…"
        progress = ProgressEvent(turn_id=turn_id, seq=2, message=message)
        yield progress.model_dump_json() + "\n"
        data = await reading
    except Exception:
        event = "snapshot_read_failed" if diagnosing else "balance_read_failed"
        if reading_package:
            event = "package_read_failed"
        audit.error("mode=%s event=%s turn_id=%s", mode, event, turn_id)
        error = ErrorEvent(
            turn_id=turn_id,
            seq=3,
            code="billing_unavailable",
            message=(
                "Не удалось получить данные счёта. Попробуйте позже."
                if diagnosing or reading_package
                else "Не удалось получить баланс. Попробуйте позже."
            ),
        )
        yield error.model_dump_json() + "\n"
        return
    finally:
        if not reading.done():
            reading.cancel()

    if isinstance(data, BillingSnapshot):
        audit.info(
            "mode=%s event=billing_snapshot_read turn_id=%s subscriber=%s routing=%s",
            mode,
            turn_id,
            session.subscriber,
            model.source,
        )
        calculation_started = perf_counter()
        diagnosis = diagnose_internet(data)
        audit.info("mode=%s event=rules_finished turn_id=%s duration_ms=%.3f",
                   mode, turn_id, (perf_counter() - calculation_started) * 1000)
        audit.info(
            "mode=%s event=diagnosis_calculated turn_id=%s subscriber=%s "
            "routing=%s reason=%s missing_fact=%s",
            mode, turn_id,
            session.subscriber,
            model.source,
            diagnosis.reason,
            diagnosis.missing_fact,
        )
        result = DiagnosisEvent(
            mode=mode,
            turn_id=turn_id,
            seq=3,
            decision="self" if diagnosis.reason is not None else "handoff",
            cards=[build_diagnosis_card(diagnosis)],
            diagnosis=diagnosis,
        )
        yield result.model_dump_json(exclude={"message"}) + "\n"
        return

    audit.info(
        "mode=%s event=%s turn_id=%s subscriber=%s available=%s routing=%s",
        mode,
        "package_read" if reading_package else "balance_read",
        turn_id,
        session.subscriber,
        data is not None,
        model.source,
    )
    result = ResultEvent(
        turn_id=turn_id,
        seq=3,
        decision="self",
        cards=[PackageCard(remaining_internet_bytes=data) if reading_package else BalanceCard(amount_kopecks=data)],
    )
    yield result.model_dump_json(exclude={"message"}) + "\n"


@app.post(
    "/api/chat",
    response_model=None,
    response_class=StreamingResponse,
    responses={
        200: {"content": {"application/x-ndjson": {}}},
        401: {"model": ErrorResponse},
    },
)
async def chat(
    request: ChatRequest,
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> StreamingResponse | JSONResponse:
    mode = os.getenv("BILLING_MODE", "simulator")
    turn_id = uuid4()
    profile_started = perf_counter()
    try:
        if mode == "stand":
            session = await stand.resolve(authorization, connection=getattr(http_request.app.state, "stand_connection", None))
            audit.info("mode=stand event=profile_resolved turn_id=%s duration_ms=%.3f",
                       turn_id, (perf_counter() - profile_started) * 1000)
        elif mode == "simulator":
            session = resolve_demo_session(authorization)
        else:
            raise stand.StandUnavailable("configuration")
    except stand.InvalidStandSession:
        session = None
    except stand.StandUnavailable as error:
        audit.error("mode=stand event=profile_unavailable turn_id=%s reason=%s", turn_id, error.reason)
        return JSONResponse(status_code=503, content={"error": {
            "code": "billing_unavailable", "message": "Данные счёта временно недоступны."}},
            headers={"Cache-Control": "no-store"})
    if session is None:
        error = ErrorResponse(
            error=ErrorDetail(
                code="invalid_session",
                message="Сессия недействительна. Откройте чат заново.",
            ),
        )
        return JSONResponse(
            content=error.model_dump(),
            status_code=401,
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )

    return StreamingResponse(
        stream_chat(
            request.text, session, turn_id=turn_id,
            dialogue_states=http_request.app.state.dialogue_states,
            session_key=session_fingerprint(authorization, mode),
            charge_selection=request.charge_selection,
            charge_execution=http_request.app.state.charge_execution,
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )
