from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


NonNegativeInt = Annotated[int, Field(ge=0)]
DiagnosisReason = Annotated[int, Field(ge=1, le=8)]


class ChargeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    choice_set_id: str = Field(min_length=1, max_length=160)
    operation_id: str = Field(min_length=1, max_length=160)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str | None = Field(default=None, min_length=1, max_length=2000)
    charge_selection: ChargeSelection | None = None
    conversation_id: UUID | None = None

    @model_validator(mode="after")
    def exactly_one_input(self):
        if (self.text is None) == (self.charge_selection is None):
            raise ValueError("Provide either text or charge_selection")
        return self


class BalanceCard(BaseModel):
    type: Literal["balance"] = "balance"
    title: str = "Баланс"
    amount_kopecks: int | None
    currency: Literal["RUB"] = "RUB"


class DiagnosisCard(BaseModel):
    type: Literal["diagnosis"] = "diagnosis"
    title: str
    reason: DiagnosisReason | None
    top_up_kopecks: NonNegativeInt | None
    currency: Literal["RUB"] = "RUB"
    next_step_text: str | None = None
    next_step_url: Literal["https://whitelist.motivtelecom.ru/"] | None = None


class PackageCard(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["package"] = "package"
    title: str = "Остаток интернет-пакета"
    remaining_internet_bytes: NonNegativeInt | None


class NativePackageCard(BaseModel):
    type: Literal["package"] = "package"
    title: str = "Остаток интернет-пакета"
    remaining_gigabytes: str | None = None
    remaining_internet_bytes: None = None


class TariffCard(BaseModel):
    type: Literal["tariff"] = "tariff"
    title: str = "Тариф"
    name: str | None = None
    subscription_fee_kopecks: NonNegativeInt | None = None


class BillingDateCard(BaseModel):
    type: Literal["billing_date"] = "billing_date"
    title: str = "Следующее списание"
    next_billing_date: date | None = None


class ServiceOfferCard(BaseModel):
    type: Literal["service_offer"] = "service_offer"
    offer_id: str
    name: str
    action: Literal["activate", "deactivate"]
    price_kopecks: NonNegativeInt
    period: str
    conditions: str


class HandoffOfferCard(BaseModel):
    type: Literal["handoff_offer"] = "handoff_offer"
    offer_id: str
    title: str = "Передать оператору"
    summary: str
    checked: list[str] = Field(default_factory=list)


class TurnEvent(BaseModel):
    turn_id: UUID
    seq: int


class AcceptedEvent(TurnEvent):
    type: Literal["accepted"] = "accepted"


class ProgressEvent(TurnEvent):
    type: Literal["progress"] = "progress"
    message: str


class ResultEvent(TurnEvent):
    type: Literal["result"] = "result"
    decision: Literal["self", "clarify", "handoff"]
    cards: list[BalanceCard | DiagnosisCard | PackageCard | NativePackageCard | TariffCard | BillingDateCard | ServiceOfferCard | HandoffOfferCard] = Field(default_factory=list)
    message: str | None = None


class ChargeChoice(BaseModel):
    id: str
    occurred_on: date
    amount_kopecks: Annotated[int, Field(gt=0)]
    description: str


class ChargeState(BaseModel):
    status: Literal["clarify_period", "clarify_amount", "choose_operation", "invalid_selection", "matched", "empty_period", "not_found"]
    choice_set_id: str | None = None
    choices: list[ChargeChoice] = Field(default_factory=list)


class ChargeEvent(ResultEvent):
    mode: Literal["simulator", "stand"] = "simulator"
    charge: ChargeState


class HandoffState(BaseModel):
    status: Literal["accepted", "rejected", "unknown"]
    id: str | None = None


class HandoffEvent(ResultEvent):
    mode: Literal["simulator", "stand"] = "simulator"
    handoff: HandoffState


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class ErrorEvent(TurnEvent):
    type: Literal["error"] = "error"
    code: str
    message: str


BillingField = Literal[
    "balance_kopecks",
    "subscription_fee_kopecks",
    "remaining_internet_bytes",
    "billing_status",
    "next_billing_date",
    "allowlist_restriction_active",
    "service_codes",
    "service_list_complete",
]
DiagnosisNextStep = Literal[
    "show_allowed_services",
    "open_sim_verification",
    "top_up_then_toggle_airplane_mode",
    "offer_tariff_reset_or_extra_data",
    "top_up_balance",
    "offer_enable_mobile_internet",
    "offer_disable_accessible_internet",
    "check_apn_settings",
]


class BillingSnapshot(BaseModel):
    """Normalized billing data for the current subscriber."""

    model_config = ConfigDict(extra="forbid", strict=True)

    balance_kopecks: int | None = None
    subscription_fee_kopecks: NonNegativeInt | None = None
    remaining_internet_bytes: NonNegativeInt | None = None
    billing_status: int | None = None
    next_billing_date: date | None = None
    allowlist_restriction_active: bool | None = None
    service_codes: list[int] = Field(default_factory=list)
    service_list_complete: bool = False


class CheckedFact(BaseModel):
    """A verified value copied from the named field in the billing snapshot."""

    model_config = ConfigDict(extra="forbid", strict=True)

    field: BillingField
    value: int | bool | date | list[int]


class DiagnosisResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reason: DiagnosisReason | None
    checked_facts: list[CheckedFact]
    top_up_kopecks: NonNegativeInt | None
    next_step: DiagnosisNextStep | None
    missing_fact: BillingField | None


class DiagnosisEvent(ResultEvent):
    mode: Literal["simulator", "stand"] = "simulator"
    diagnosis: DiagnosisResult
