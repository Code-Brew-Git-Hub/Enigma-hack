import asyncio
from datetime import date

from ..contracts import BillingSnapshot
from ..session import DemoSession


_STATUS_3 = BillingSnapshot(
    balance_kopecks=30_000,
    subscription_fee_kopecks=35_000,
    remaining_internet_bytes=0,
    billing_status=3,
    next_billing_date=date(2026, 12, 23),
    allowlist_restriction_active=False,
    service_codes=[1244],
    service_list_complete=True,
)

_SNAPSHOTS = {
    "A": BillingSnapshot(balance_kopecks=0),
    "B": BillingSnapshot(balance_kopecks=30_000),
    "missing": BillingSnapshot(),
    "package-positive": BillingSnapshot(remaining_internet_bytes=2_500_000_000),
    "package-zero": BillingSnapshot(remaining_internet_bytes=0),
    "charge": BillingSnapshot(),
    "charge-empty": BillingSnapshot(),
    "charge-error": BillingSnapshot(),
    "handoff-rejected": BillingSnapshot(),
    "handoff-timeout": BillingSnapshot(),
    "diag-status-3": _STATUS_3,
    "diag-balance-310": _STATUS_3.model_copy(update={"balance_kopecks": 31_000}, deep=True),
    "diag-status-null": _STATUS_3.model_copy(update={"billing_status": None}, deep=True),
}


async def read_snapshot(session: DemoSession) -> BillingSnapshot:
    # A short wait makes the progress event observable during local integration.
    await asyncio.sleep(0.25)
    return _SNAPSHOTS[session.subscriber].model_copy(deep=True)


async def read_balance(session: DemoSession) -> int | None:
    return (await read_snapshot(session)).balance_kopecks
