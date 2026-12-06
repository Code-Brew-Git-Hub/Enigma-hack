import json
import os
import re
from dataclasses import dataclass
from typing import Literal

import httpx


_BALANCE_DEMO_PHRASES = {
    "баланс",
    "мой баланс",
    "проверь баланс",
    "скока денег осталось",
    "сколько денег осталось",
}
_PACKAGE_DEMO_PHRASES = {"остаток пакета", "сколько гигабайт осталось", "остаток интернет-пакета"}
_TARIFF_DEMO_PHRASES = {"мой тариф", "какой у меня тариф", "тариф"}
_DATE_DEMO_PHRASES = {"дата списания", "когда спишут абонплату", "следующее списание"}
_INTERNET_TOPIC = re.compile(r"\b(?:инет\w*|интернет\w*|мобильн\w+ данн\w+)\b")
_INTERNET_FAILURE = re.compile(
    r"\b(?:не\s+(?:работа\w*|груз\w*|открыва\w*|лов\w*|роб\w*)|пропал\w*|отвалил\w*)\b"
)


@dataclass(frozen=True)
class ModelConnection:
    client: httpx.AsyncClient
    name: str
    source: Literal["mock", "configured", "gigachat", "clarification"]
    metrics: dict | None = None


def _mock_completion(request: httpx.Request) -> httpx.Response:
    text = json.loads(request.content)["messages"][-1]["content"]
    phrase = " ".join(text.lower().rstrip("?!., ").split())
    requests = []
    clauses = {clause.strip() for clause in re.split(r"[,.!?;]+|\bи\b", phrase)}
    if clauses & _BALANCE_DEMO_PHRASES:
        requests.append({"intent": "check_balance", "goal": "read", "slots": {}})
    if clauses & _PACKAGE_DEMO_PHRASES:
        requests.append({"intent": "package_status", "goal": "read", "slots": {}})
    if _INTERNET_TOPIC.search(phrase) and _INTERNET_FAILURE.search(phrase):
        requests.append({"intent": "internet_not_working", "goal": "diagnose", "slots": {}})
    if clauses & _TARIFF_DEMO_PHRASES:
        requests.append({"intent": "check_tariff", "goal": "read", "slots": {}})
    if clauses & _DATE_DEMO_PHRASES:
        requests.append({"intent": "next_charge_date", "goal": "read", "slots": {}})
    if phrase in {"передать оператору", "соедините с оператором"}:
        requests.append({"intent": "unknown", "goal": "escalate", "slots": {}})
    if any(re.search(r"\b(?:списали|списание|списания|сняли|верните)\b", clause)
           for clause in clauses - _DATE_DEMO_PHRASES):
        slots = {}
        amount = re.search(r"\d+(?:[,.]\d{1,2})?\s*₽", text)
        day = re.search(r"\d{4}-\d{2}-\d{2}|\b(?:позавчерашние|вчерашнее|сегодняшнего|позавчера|вчера|сегодня)\b", text, re.I)
        if amount:
            slots["amount_text"] = amount[0]
        if day:
            slots["date_text"] = day[0]
        requests.append({"intent": "dispute_charge", "goal": "refund" if "верните" in phrase else "explain", "slots": slots})
    if not requests:
        goal = "clarify_balance_or_data" if phrase == "сколько осталось" else "clarify"
        requests.append({"intent": "unknown", "goal": goal, "slots": {}})
    content = json.dumps({"requests": requests})
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def model_connection() -> ModelConnection:
    from .gigachat_client import setting
    provider = setting("MODEL_PROVIDER", "auto").lower()
    if provider == "gigachat":
        from .gigachat_client import connection
        client, name, metrics = connection()
        return ModelConnection(client, name, "gigachat", metrics)
    if provider not in ("auto", "mock", "openai"):
        raise ValueError("Unknown MODEL_PROVIDER")
    base_url = os.getenv("MODEL_BASE_URL", "").strip()
    name = os.getenv("MODEL_NAME", "").strip()
    api_key = os.getenv("MODEL_API_KEY", "").strip()
    if provider == "mock" or (provider == "auto" and not any((base_url, name, api_key))):
        client = httpx.AsyncClient(
            base_url="https://model.invalid/v1/",
            transport=httpx.MockTransport(_mock_completion),
        )
        return ModelConnection(client, "local-routing-stub", "mock")

    url = httpx.URL(base_url)
    if not name or url.scheme not in ("http", "https") or not url.host:
        raise ValueError("MODEL_BASE_URL and MODEL_NAME must be configured")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    client = httpx.AsyncClient(base_url=url, headers=headers, timeout=5.0)
    return ModelConnection(client, name, "configured")
