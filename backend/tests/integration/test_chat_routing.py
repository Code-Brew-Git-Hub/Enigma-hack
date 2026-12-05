import json

import httpx
from fastapi.testclient import TestClient

from app import main
from app.model_client import ModelConnection


def test_model_route_reads_only_the_authenticated_balance(monkeypatch, caplog):
    model_requests = []

    def model_response(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        text = payload["messages"][-1]["content"]
        model_requests.append(text)
        assert payload["model"] == "test-model"
        assert request.url.path == "/v1/chat/completions"
        assert "authorization" not in request.headers
        assert "demo-" not in request.content.decode()
        intent, goal = (
            ("check_balance", "read")
            if text == "скока денег осталось"
            else ("unknown", "clarify_balance_or_data")
        )
        content = json.dumps({"requests": [{"intent": intent, "goal": goal, "slots": {}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    def connection():
        return ModelConnection(
            httpx.AsyncClient(
                base_url="https://model.invalid/v1/",
                transport=httpx.MockTransport(model_response),
            ),
            "test-model",
            "mock",
        )

    monkeypatch.setattr(main, "model_connection", connection)
    caplog.set_level("INFO", logger=main.audit.name)
    client = TestClient(main.app)
    for token, subscriber, amount in (("demo-a", "A", 0), ("demo-b", "B", 30000)):
        response = client.post(
            "/api/chat",
            headers={"Authorization": f"Bearer {token}"},
            json={"text": "скока денег осталось"},
        )
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        assert [event["type"] for event in events] == ["accepted", "progress", "result"]
        assert events[-1]["cards"][0]["amount_kopecks"] == amount
        assert f"turn_id={events[-1]['turn_id']} subscriber={subscriber}" in caplog.text

    clarification = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer demo-a"},
        json={"text": "сколько осталось?"},
    )
    result = json.loads(clarification.text.splitlines()[-1])
    assert result["decision"] == "clarify"
    assert result["message"] == "Деньги или гигабайты?"
    assert not any("event=balance_read " in record.message and result["turn_id"] in record.message
                   for record in caplog.records)

    invalid = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer invalid"},
        json={"text": "скока денег осталось"},
    )
    assert invalid.status_code == 401
    assert model_requests == ["скока денег осталось", "скока денег осталось", "сколько осталось?"]
