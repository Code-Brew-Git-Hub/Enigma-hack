import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.billing import stand
from app.model_client import ModelConnection


@pytest.mark.parametrize(("country_section", "status", "expected"), [
    ("Турция", 200, "7 ₽ за минуту"),
    ("Роуминг в Греции", 200, "не нашлось подтверждённых условий"),
    ("Роуминг по миру", 200, "не нашлось подтверждённых условий"),
    ("Турция", 503, "временно недоступен"),
])
def test_chat_uses_only_relevant_kb_excerpts(monkeypatch, country_section, status, expected):
    queries = []
    calls = []

    def billing(request):
        calls.append((request.method, request.url.path))
        assert request.headers["authorization"] == "Bearer stand-a"
        if request.url.path == "/profile":
            return httpx.Response(200, json={"owner": {"msisdn": "synthetic-owner"}})
        assert request.url.path == "/kb/search"
        query = request.url.params["q"]
        assert request.url.params["limit"] == "5"
        queries.append(query)
        if query == "настройка APN":
            return httpx.Response(200, json={"results": [
                {"title": "Интернет", "section": "Особенности",
                 "text": "Тарификация не относится к настройке.\nAPN: test.example\nОграничение скорости.", "url": ""},
                {"title": "Роуминг", "section": "Архив", "text": "999 ₽"},
            ]})
        return httpx.Response(status, json={"results": [
            {"title": "Роуминг", "section": country_section, "text": "Звонки: 7 ₽ за минуту"},
            {"title": "Роуминг", "section": "Италия", "text": "999 ₽ за минуту"},
        ]})

    def completion(request):
        instructions, reply = json.loads(request.content)["messages"]
        phrase = reply["content"]
        if phrase == "Сколько стоит роуминг?":
            parsed = {"intent": "roaming", "goal": "lookup", "slots": {}}
        elif phrase == "А в Турции?":
            assert "тема предыдущего сообщения — роуминг" in instructions["content"]
            parsed = {"intent": "roaming", "goal": "lookup", "slots": {"country_text": "Турции"}}
        else:
            assert phrase == "Как настроить APN?"
            parsed = {"intent": "device_settings", "goal": "guide", "slots": {}}
        content = json.dumps({"requests": [parsed]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setenv("BILLING_MODE", "stand")
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(
        base_url=stand.STAND_URL, transport=httpx.MockTransport(billing)))
    monkeypatch.setattr(main, "model_connection", lambda: ModelConnection(
        httpx.AsyncClient(base_url="https://model.invalid/", transport=httpx.MockTransport(completion)),
        "test", "mock",
    ))

    def ask(client, phrase, conversation):
        result = client.post("/api/chat", json={"text": phrase, "conversation_id": str(conversation)},
                             headers={"Authorization": "Bearer stand-a"})
        assert result.status_code == 200
        events = [json.loads(line) for line in result.text.splitlines()]
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        assert len({e["turn_id"] for e in events}) == 1
        return events

    with TestClient(main.app) as client:
        thread = uuid4()
        assert ask(client, "Сколько стоит роуминг?", thread)[-1]["message"] == "О какой стране хотите узнать?"
        assert queries == []
        roaming = ask(client, "А в Турции?", thread)
        assert [e["type"] for e in roaming] == ["accepted", "progress", "result"]
        assert roaming[-1]["decision"] == "self"
        assert expected in roaming[-1]["message"]
        assert "999" not in roaming[-1]["message"]
        if country_section != "Турция":
            assert "7 ₽" not in roaming[-1]["message"]
        apn = ask(client, "Как настроить APN?", uuid4())
        assert [e["type"] for e in apn] == ["accepted", "progress", "result"]
        assert "APN: test.example" in apn[-1]["message"]
        assert "999" not in apn[-1]["message"]
        assert "Ограничение скорости" not in apn[-1]["message"]

    assert queries == ["роуминг Турции", "настройка APN"]
    assert calls == [("GET", "/profile"), ("GET", "/profile"), ("GET", "/kb/search"),
                     ("GET", "/profile"), ("GET", "/kb/search")]
