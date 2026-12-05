from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=2000)


class BalanceCard(BaseModel):
    type: Literal["balance"] = "balance"
    title: str = "Баланс"
    amount_kopecks: int | None
    currency: Literal["RUB"] = "RUB"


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
    decision: Literal["self", "clarify"]
    cards: list[BalanceCard] = Field(default_factory=list)
    message: str | None = None


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class ErrorEvent(TurnEvent):
    type: Literal["error"] = "error"
    code: str
    message: str
