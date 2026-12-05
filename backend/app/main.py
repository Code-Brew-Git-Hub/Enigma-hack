import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse, StreamingResponse

from .billing.simulator import read_balance, read_snapshot
from .contracts import (
    AcceptedEvent,
    BalanceCard,
    BillingSnapshot,
    ChatRequest,
    DiagnosisEvent,
    ErrorDetail,
    ErrorEvent,
    ErrorResponse,
    ProgressEvent,
    ResultEvent,
)
from .diagnosis_card import build_diagnosis_card
from .dialogue.routing import route_text
from .model_client import model_connection
from .rules.internet import diagnose_internet
from .session import DemoSession, resolve_demo_session

app = FastAPI(title="EnigmaHack — локальный имитатор")
audit = logging.getLogger("uvicorn.error").getChild("enigma.billing")

async def stream_chat(text: str, session: DemoSession) -> AsyncIterator[str]:
    turn_id = uuid4()
    yield AcceptedEvent(turn_id=turn_id, seq=1).model_dump_json() + "\n"

    try:
        model = model_connection()
    except (ValueError, httpx.InvalidURL):
        error = ErrorEvent(
            turn_id=turn_id,
            seq=2,
            code="routing_unavailable",
            message="Не удалось настроить разбор запроса. Попробуйте позже.",
        )
        yield error.model_dump_json() + "\n"
        return

    async with model.client as client:
        route = await route_text(text, client=client, model=model.name)

    if route.decision != "self" or route.next_step not in ("read_balance", "diagnose_internet"):
        if route.decision == "clarify":
            decision = "clarify"
            message = route.question
        else:
            decision = "handoff"
            message = "Этот вопрос пока не могу решить в чате."
        result = ResultEvent(turn_id=turn_id, seq=2, decision=decision, message=message)
        yield result.model_dump_json(exclude_none=True) + "\n"
        return

    diagnosing = route.next_step == "diagnose_internet"
    reading = asyncio.create_task(read_snapshot(session) if diagnosing else read_balance(session))
    try:
        message = "Проверяю данные счёта…" if diagnosing else "Проверяю баланс…"
        progress = ProgressEvent(turn_id=turn_id, seq=2, message=message)
        yield progress.model_dump_json() + "\n"
        data = await reading
    except Exception:
        event = "snapshot_read_failed" if diagnosing else "balance_read_failed"
        audit.error("mode=simulator event=%s turn_id=%s", event, turn_id)
        error = ErrorEvent(
            turn_id=turn_id,
            seq=3,
            code="billing_unavailable",
            message=(
                "Не удалось получить данные счёта. Попробуйте позже."
                if diagnosing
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
            "mode=simulator event=billing_snapshot_read turn_id=%s subscriber=%s routing=%s",
            turn_id,
            session.subscriber,
            model.source,
        )
        diagnosis = diagnose_internet(data)
        audit.info(
            "mode=simulator event=diagnosis_calculated turn_id=%s subscriber=%s "
            "routing=%s reason=%s missing_fact=%s",
            turn_id,
            session.subscriber,
            model.source,
            diagnosis.reason,
            diagnosis.missing_fact,
        )
        result = DiagnosisEvent(
            turn_id=turn_id,
            seq=3,
            decision="self" if diagnosis.reason is not None else "handoff",
            cards=[build_diagnosis_card(diagnosis)],
            diagnosis=diagnosis,
        )
        yield result.model_dump_json(exclude={"message"}) + "\n"
        return

    audit.info(
        "mode=simulator event=balance_read turn_id=%s subscriber=%s available=%s routing=%s",
        turn_id,
        session.subscriber,
        data is not None,
        model.source,
    )
    result = ResultEvent(
        turn_id=turn_id,
        seq=3,
        decision="self",
        cards=[BalanceCard(amount_kopecks=data)],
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
    authorization: Annotated[str | None, Header()] = None,
) -> StreamingResponse | JSONResponse:
    session = resolve_demo_session(authorization)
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
        stream_chat(request.text, session),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )
