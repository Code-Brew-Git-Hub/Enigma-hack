import json
import os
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


@dataclass(frozen=True)
class ModelConnection:
    client: httpx.AsyncClient
    name: str
    source: Literal["mock", "configured"]


def _mock_completion(request: httpx.Request) -> httpx.Response:
    text = json.loads(request.content)["messages"][-1]["content"]
    phrase = " ".join(text.lower().rstrip("?!., ").split())
    if phrase in _BALANCE_DEMO_PHRASES:
        intent, goal = "check_balance", "read"
    elif phrase == "сколько осталось":
        intent, goal = "unknown", "clarify_balance_or_data"
    else:
        intent, goal = "unknown", "clarify"
    content = json.dumps({"requests": [{"intent": intent, "goal": goal, "slots": {}}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def model_connection() -> ModelConnection:
    base_url = os.getenv("MODEL_BASE_URL", "").strip()
    name = os.getenv("MODEL_NAME", "").strip()
    api_key = os.getenv("MODEL_API_KEY", "").strip()
    if not any((base_url, name, api_key)):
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
