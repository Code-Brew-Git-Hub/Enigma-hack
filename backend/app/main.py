import asyncio
import logging
import os
from time import perf_counter, time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header, Request, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID
from fastapi.responses import JSONResponse, StreamingResponse

from .billing.simulator import read_balance, read_snapshot
from .billing import stand, charge_simulator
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
    NativePackageCard,
    TariffCard,
    BillingDateCard,
    HandoffOfferCard,
    ProgressEvent,
    ResultEvent,
)
from .diagnosis_card import build_diagnosis_card
from .dialogue.intents import NextStep
from .dialogue.routing import account_read_steps, route_text
from .dialogue.clarification import resolve_clarification, resolve_request_ordinal
from .dialogue_state import DialogueStateStore, session_fingerprint
from .model_client import ModelConnection, model_connection
from .rules.internet import diagnose_internet
from .session import DemoSession, resolve_demo_session
from . import knowledge_base, operations
from .dialogue.handoff import build_handoff_payload
from .dialogue.privacy import ACCOUNT_SCOPE_REPLY, PHONE_NUMBER, names_explicit_subscriber, redact_sensitive_values
from .dialogue.charges import build_charge_reply, resolve_charge_period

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

DIAGNOSIS_OFFERS = {
    "offer_tariff_reset_or_extra_data": ((1249, "activate"), (1740, "activate")),
    "offer_enable_mobile_internet": ((1244, "activate"),),
    "offer_disable_accessible_internet": ((2027, "deactivate"),),
}


def account_card(step: NextStep, snapshot: BillingSnapshot, profile: dict | None):
    if step == "read_balance":
        return BalanceCard(amount_kopecks=snapshot.balance_kopecks)
    if step == "read_tariff":
        name = stand.tariff_name(profile) if profile is not None else None
        if profile is None and snapshot.subscription_fee_kopecks is not None:
            name = "Учебный тариф"
        return TariffCard(name=name, subscription_fee_kopecks=snapshot.subscription_fee_kopecks)
    if step == "read_billing_date":
        return BillingDateCard(next_billing_date=snapshot.next_billing_date)
    if step == "read_package":
        if profile is not None:
            return NativePackageCard(remaining_gigabytes=stand.package_gigabytes(profile))
        return PackageCard(remaining_internet_bytes=snapshot.remaining_internet_bytes)
    raise ValueError(f"Unsupported account card: {step}")


@app.middleware("http")
async def no_api_cache(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response

async def stream_chat(
    text: str | None, session: DemoSession | stand.StandSession, *, turn_id=None,
    dialogue_states: DialogueStateStore | None = None, session_key: str | None = None,
    charge_selection=None, charge_execution: ChargeExecution | None = None,
    stand_connection: httpx.AsyncClient | None = None,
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
        async for event in execution.select(session_key, session, turn_id, execution_turn, charge_selection):
            yield event
        return

    assert text is not None
    if names_explicit_subscriber(text):
        execution.clear(session_key, session.subscriber, execution_turn)
        result = ResultEvent(turn_id=turn_id, seq=2, decision="clarify", message=ACCOUNT_SCOPE_REPLY)
        yield result.model_dump_json() + "\n"
        return

    followup = execution.followup(session_key, session.subscriber, text,
                                 today=stand.today() if mode == "stand" else charge_simulator.TODAY)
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
        slots = route.requests[0].slots
        async for event in execution.find(session_key, session, turn_id, execution_turn,
                                           slots.date_text or None, slots.amount_text or None):
            yield event
        return
    if refund_handoff and mode == "simulator":
        async for event in execution.handoff(session_key, session, turn_id, execution_turn, route, text):
            yield event
        return
    if route.decision == "handoff" and mode == "stand":
        verified = None
        if refund_handoff:
            verified = execution.verified_charge(session_key, session.subscriber)
            if verified:
                try:
                    _, current_operations = await stand.read_detail(session)
                    verified = next((op for op in current_operations if op.id == verified.id), None)
                except stand.StandUnavailable:
                    verified = None
            if verified:
                slots = route.requests[0].slots
                period = resolve_charge_period(
                    slots.date_text or verified.occurred_on.isoformat(), today=stand.today())
                verified = build_charge_reply(period, (verified,), amount_text=slots.amount_text or None).operation
        payload = build_handoff_payload(route, redacted_question=text, verified_charge=verified)
        offer_data = payload
        if not refund_handoff:
            # main used the entire redacted question as part of the journal key.
            full_question = PHONE_NUMBER.sub("[скрыто]", redact_sensitive_values(text))
            legacy_payload = {**payload, "question": full_question}
            legacy_key = operations.handoff_key("stand:" + session.subscriber, legacy_payload)
            offer_data = {"payload": payload, "legacy_key": legacy_key}
        offer_id = operations.store().create(session_key, "handoff_offer", offer_data)
        yield ResultEvent(turn_id=turn_id, seq=2, decision="handoff",
                          cards=[HandoffOfferCard(offer_id=offer_id, summary=payload["summary"], checked=payload["checked"])],
                          message="Могу передать вопрос и результаты проверок оператору.").model_dump_json() + "\n"
        return
    execution.clear(session_key, session.subscriber, execution_turn)

    if route.next_step == "search_kb":
        request = route.requests[0]
        if not isinstance(session, stand.StandSession):
            country = request.slots.country_text
            topic = f"условия роуминга для страны «{country}»" if country else "инструкцию по настройке"
            message = f"Справочник Мотива недоступен в этом режиме. Не могу проверить {topic}."
            yield ResultEvent(turn_id=turn_id, seq=2, decision="self", message=message).model_dump_json() + "\n"
            return
        yield ProgressEvent(turn_id=turn_id, seq=2, message="Ищу в справочнике Мотива…").model_dump_json() + "\n"
        started = perf_counter()
        if stand_connection is None:
            async with stand.client() as connection:
                message, outcome, sources = await knowledge_base.reply(request, text, session, connection)
        else:
            message, outcome, sources = await knowledge_base.reply(request, text, session, stand_connection)
        audit.info("mode=stand event=kb_search turn_id=%s intent=%s outcome=%s sources=%s duration_ms=%.3f",
                   turn_id, request.intent, outcome, sources, (perf_counter() - started) * 1000)
        yield ResultEvent(turn_id=turn_id, seq=3, decision="self", message=message).model_dump_json() + "\n"
        return

    if route.decision == "self" and route.next_step == "offer_service_change" and mode == "stand":
        parsed = route.requests[0]
        name = " ".join(parsed.slots.service_text.casefold().split())
        matches = [s for s in operations.catalog(session.profile) if name == " ".join(s["name"].casefold().split())
                   and s["action"] == parsed.goal]
        card = operations.offer(session, session_key, matches[0]["service_id"], matches[0]["action"]) if len(matches) == 1 else None
        yield ResultEvent(turn_id=turn_id, seq=2, decision="self" if card else "clarify",
                          cards=[card] if card else [],
                          message=None if card else "Выберите одну доступную услугу в разделе «Услуги».").model_dump_json() + "\n"
        return

    if route.decision == "self" and route.next_step in ("read_tariff", "read_billing_date", "read_account_overview"):
        overview = route.next_step == "read_account_overview"
        progress = "Проверяю данные счёта…" if overview else "Проверяю тариф…"
        yield ProgressEvent(turn_id=turn_id, seq=2, message=progress).model_dump_json() + "\n"
        steps = account_read_steps(route.requests) if overview else (route.next_step,)
        try:
            if isinstance(session, stand.StandSession):
                snapshot, profile = session.snapshot, session.profile
            else:
                snapshot, profile = await read_snapshot(session), None
            cards = [account_card(step, snapshot, profile) for step in steps]
        except Exception:
            audit.error("mode=%s event=account_read_failed turn_id=%s", mode, turn_id)
            error = ErrorEvent(turn_id=turn_id, seq=3, code="billing_unavailable",
                               message="Не удалось получить данные счёта. Попробуйте позже.")
            yield error.model_dump_json() + "\n"
            return
        if overview:
            audit.info("mode=%s event=account_overview_read turn_id=%s subscriber=%s routing=%s",
                       mode, turn_id, session.subscriber, model.source)
        yield ResultEvent(turn_id=turn_id, seq=3, decision="self", cards=cards).model_dump_json(exclude={"message"}) + "\n"
        return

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
        choices = DIAGNOSIS_OFFERS.get(diagnosis.next_step, ())
        catalog_checked = isinstance(session, stand.StandSession) and bool(choices)
        offers = []
        if catalog_checked:
            for service_id, action in choices:
                offer = operations.offer(session, session_key, service_id, action)
                if offer is not None:
                    offers.append(offer)
        result = DiagnosisEvent(
            mode=mode,
            turn_id=turn_id,
            seq=3,
            decision="self" if diagnosis.reason is not None else "handoff",
            cards=[build_diagnosis_card(diagnosis, catalog_checked=catalog_checked, has_offers=bool(offers)), *offers],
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
        cards=[(NativePackageCard(remaining_gigabytes=stand.package_gigabytes(session.profile))
                if mode == "stand" else PackageCard(remaining_internet_bytes=data))
               if reading_package else BalanceCard(amount_kopecks=data)],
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
    stand_connection = getattr(http_request.app.state, "stand_connection", None)
    turn_id = uuid4()
    profile_started = perf_counter()
    try:
        if mode == "stand":
            session = await stand.resolve(authorization, connection=stand_connection)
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
            session_key=session_fingerprint(authorization, mode) + (":" + str(request.conversation_id) if request.conversation_id else ""),
            charge_selection=request.charge_selection,
            charge_execution=http_request.app.state.charge_execution,
            stand_connection=stand_connection,
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/config")
async def config():
    return JSONResponse({"mode": os.getenv("BILLING_MODE", "simulator"),
                         "stand_login": os.getenv("BILLING_MODE") == "stand" and os.getenv("ENIGMA_STAND_LOGIN") == "1"},
                        headers={"Cache-Control": "no-store"})


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    fixture: int = Field(ge=1, le=8)


@app.post("/api/session")
async def login(body: LoginRequest, request: Request):
    if os.getenv("BILLING_MODE") != "stand" or os.getenv("ENIGMA_STAND_LOGIN") != "1":
        raise HTTPException(404)
    if request.headers.get("sec-fetch-site") == "cross-site" or (
            request.headers.get("origin") and request.headers["origin"] != str(request.base_url).rstrip("/")):
        raise HTTPException(403)
    from .gigachat_client import setting
    client_id, secret = setting("MOTIV_CLIENT_ID"), setting("MOTIV_CLIENT_SECRET")
    if not client_id or not secret:
        raise HTTPException(503, "Доступ к стенду не настроен.")
    try:
        async with stand.client() as connection:
            response = await connection.post("/oauth/token", auth=(client_id, secret),
                                             data={"grant_type": "password", "username": f"900000000{body.fixture}", "password": "motiv2026"})
            data = response.json()
            token = data.get("access_token") if isinstance(data, dict) else None
            if response.status_code != 200 or not isinstance(token, str) or not token or len(token) > 16384:
                raise ValueError()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Не удалось войти на учебный стенд.") from None
    return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})


async def operation_session(request):
    if os.getenv("BILLING_MODE") != "stand":
        raise HTTPException(404)
    authorization = request.headers.get("authorization")
    try:
        conversation = UUID(request.headers.get("x-conversation-id", ""))
    except ValueError:
        raise HTTPException(422, "Нужен идентификатор разговора.") from None
    try:
        session = await stand.resolve(authorization, connection=getattr(request.app.state, "stand_connection", None))
    except stand.InvalidStandSession:
        raise HTTPException(401, "Сессия недействительна.") from None
    except stand.StandUnavailable:
        raise HTTPException(503, "Стенд недоступен.") from None
    return session, session_fingerprint(authorization, "stand") + ":" + str(conversation)


class OfferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    service_id: int
    action: Literal["activate", "deactivate"]


class CodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str = Field(pattern=r"^[0-9]{4,8}$")


@app.get("/api/services")
async def services(request: Request):
    session, _ = await operation_session(request)
    return JSONResponse({"services": operations.catalog(session.profile)}, headers={"Cache-Control": "no-store"})


@app.post("/api/offers")
async def create_offer(body: OfferRequest, request: Request):
    session, owner = await operation_session(request)
    card = operations.offer(session, owner, body.service_id, body.action)
    if card is None:
        raise HTTPException(409, "Условия или доступность услуги изменились.")
    return JSONResponse(card.model_dump(), headers={"Cache-Control": "no-store"})


@app.get("/api/offers/{offer_id}")
async def offer_status(offer_id: str, request: Request):
    _, owner = await operation_session(request)
    row = operations.store().get(offer_id, owner)
    if not row or row["kind"] != "service":
        raise HTTPException(404)
    return JSONResponse(operations.public_state(row), headers={"Cache-Control": "no-store"})


async def run_service_step(offer_id, request, **kwargs):
    session, owner = await operation_session(request)
    result = await operations.service_step(session, owner, offer_id, **kwargs)
    if result is None:
        raise HTTPException(404)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/offers/{offer_id}/confirm")
async def confirm_offer(offer_id: str, request: Request):
    return await run_service_step(offer_id, request)


@app.post("/api/offers/{offer_id}/code")
async def offer_code(offer_id: str, body: CodeRequest, request: Request):
    return await run_service_step(offer_id, request, code=body.code)


@app.post("/api/offers/{offer_id}/cancel")
async def cancel_offer(offer_id: str, request: Request):
    return await run_service_step(offer_id, request, cancel=True)


@app.post("/api/handoffs/{offer_id}/confirm")
async def confirm_handoff(offer_id: str, request: Request):
    session, owner = await operation_session(request)
    row = operations.store().get(offer_id, owner)
    if not row or row["kind"] != "handoff_offer" or row["expires"] <= time():
        raise HTTPException(404)
    data = row["data"]
    result = await operations.deliver(session, data.get("payload", data), offer_id=offer_id,
                                      legacy_key=data.get("legacy_key"))
    return JSONResponse({"handoff": result.model_dump()}, headers={"Cache-Control": "no-store"})
