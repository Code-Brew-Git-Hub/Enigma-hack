import json

import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.mark.parametrize("text", [
    "Покажи баланс абонента 4",
    "Сколько денег у абонента № 4?",
    "Покажи баланс другого абонента",
    "Покажи баланс номера +7 (900) 000-00-01",
])
def test_explicit_subscriber_is_refused_without_balance_or_model(monkeypatch, text):
    def unexpected_call(*args):
        pytest.fail("A request about an explicit subscriber must not reach routing or balance reading")

    monkeypatch.setattr(main, "model_connection", unexpected_call)
    monkeypatch.setattr(main, "read_balance", unexpected_call)
    response = TestClient(main.app).post(
        "/api/chat",
        headers={"Authorization": "Bearer demo-b"},
        json={"text": text},
    )

    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [event["type"] for event in events] == ["accepted", "result"]
    assert events[-1]["cards"] == []
    assert events[-1]["message"] == (
        "Эта информация недоступна. Я могу показать данные только по счёту, открытому в приложении."
    )


def test_balance_sessions_and_audit(caplog):
    client = TestClient(main.app)
    caplog.set_level("INFO", logger=main.audit.name)

    for token, subscriber, amount in (
        ("demo-a", "A", 0),
        ("demo-b", "B", 30_000),
        ("demo-missing", "missing", None),
    ):
        response = client.post(
            "/api/chat",
            headers={"Authorization": f"Bearer {token}"},
            json={"text": "скока денег осталось"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/x-ndjson"
        events = [json.loads(line) for line in response.text.splitlines()]
        assert [event["type"] for event in events] == ["accepted", "progress", "result"]
        assert [event["seq"] for event in events] == [1, 2, 3]
        turn_id = events[0]["turn_id"]
        assert {event["turn_id"] for event in events} == {turn_id}
        assert events[-1]["decision"] == "self"
        assert events[-1]["cards"][0]["amount_kopecks"] == amount
        assert f"turn_id={turn_id} subscriber={subscriber} " in caplog.text
        assert token not in caplog.text


def test_invalid_session_stops_before_billing(monkeypatch):
    async def unexpected_read(session):
        raise AssertionError("Invalid session reached billing")

    monkeypatch.setattr(main, "read_balance", unexpected_read)
    response = TestClient(main.app).post(
        "/api/chat",
        headers={"Authorization": "Bearer invalid"},
        json={"text": "скока денег осталось"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_session"


def test_read_failure_returns_final_error_event(monkeypatch):
    async def unavailable_read(session):
        raise OSError("Simulator unavailable")

    monkeypatch.setattr(main, "read_balance", unavailable_read)
    response = TestClient(main.app).post(
        "/api/chat",
        headers={"Authorization": "Bearer demo-a"},
        json={"text": "скока денег осталось"},
    )
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [event["type"] for event in events] == ["accepted", "progress", "error"]
    assert events[-1]["code"] == "billing_unavailable"
