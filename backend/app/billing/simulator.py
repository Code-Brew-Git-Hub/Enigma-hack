import asyncio
from dataclasses import dataclass

from ..contracts import BillingSnapshot, CheckedFact, DiagnosisResult
from ..session import DemoSession


@dataclass(frozen=True)
class DiagnosisPreview:
    snapshot: BillingSnapshot
    expected: DiagnosisResult


_STATUS_3 = BillingSnapshot(
    balance_kopecks=30_000,
    subscription_fee_kopecks=35_000,
    remaining_internet_bytes=0,
    billing_status=3,
    allowlist_restriction_active=False,
    service_codes=[1244],
    service_list_complete=True,
)

_DIAGNOSIS_PREVIEWS = {
    "diag-status-3": DiagnosisPreview(
        snapshot=_STATUS_3,
        expected=DiagnosisResult(
            reason=3,
            checked_facts=[CheckedFact(field="billing_status", value=3)],
            top_up_kopecks=5001,
            next_step="top_up_then_toggle_airplane_mode",
            missing_fact=None,
        ),
    ),
    "diag-status-null": DiagnosisPreview(
        snapshot=_STATUS_3.model_copy(update={"billing_status": None}, deep=True),
        expected=DiagnosisResult(
            reason=None,
            checked_facts=[CheckedFact(field="remaining_internet_bytes", value=0)],
            top_up_kopecks=None,
            next_step=None,
            missing_fact="billing_status",
        ),
    ),
}


def diagnosis_preview_for(session: DemoSession) -> DiagnosisPreview | None:
    return _DIAGNOSIS_PREVIEWS.get(session.subscriber)


async def read_balance(session: DemoSession) -> int | None:
    # A short wait makes the progress event observable during local integration.
    await asyncio.sleep(0.25)
    if preview := diagnosis_preview_for(session):
        return preview.snapshot.balance_kopecks
    return {"A": 0, "B": 30_000, "missing": None}[session.subscriber]
