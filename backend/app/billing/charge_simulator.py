"""Synthetic detail and delivery adapters. This module has no network client."""

import asyncio
from datetime import date
from uuid import uuid4

from ..contracts import HandoffState
from ..dialogue.charges import ChargeOperation


TODAY = date(2026, 12, 5)
_OPERATIONS = (
    ChargeOperation(id="synthetic-film", occurred_on=date(2026, 12, 4), amount_kopecks=7900,
                    description="Подписка Кино", service_name="Кино"),
    ChargeOperation(id="synthetic-music", occurred_on=date(2026, 12, 4), amount_kopecks=7900,
                    description="Подписка Музыка", service_name="Музыка"),
    ChargeOperation(id="synthetic-package", occurred_on=date(2026, 12, 3), amount_kopecks=12950,
                    description="Дополнительный пакет"),
)


async def read_detail(session):
    await asyncio.sleep(0)
    if session.subscriber == "charge-error":
        raise OSError("Synthetic detail unavailable")
    operations = () if session.subscriber in ("B", "charge-empty", "missing") else _OPERATIONS
    return TODAY, operations


async def deliver(session, payload):
    await asyncio.sleep(0)
    if session.subscriber == "handoff-timeout":
        # The attempt is registered by the caller before entering this adapter.
        raise TimeoutError("Synthetic acknowledgement timeout")
    if session.subscriber == "handoff-rejected":
        return HandoffState(status="rejected")
    return HandoffState(status="accepted", id="sim-" + uuid4().hex)
