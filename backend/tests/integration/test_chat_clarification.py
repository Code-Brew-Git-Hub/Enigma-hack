import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.billing import stand
from app.dialogue_state import DialogueStateStore
from app.model_client import ModelConnection


@pytest.fixture
def conversation(monkeypatch):
    calls = []

    def completion(request):
        text = json.loads(request.content)["messages"][-1]["content"]
        calls.append(text)
        if text == "Сколько осталось?":
            requests = [("unknown", "clarify_balance_or_data")]
        elif text == "Не работает интернет":
            requests = [("internet_not_working", "diagnose")]
        elif text == "Баланс и интернет":
            requests = [("check_balance", "read"), ("internet_not_working", "diagnose")]
        else:
            requests = [("unknown", "clarify")]
        content = {"requests": [{"intent": intent, "goal": goal, "slots": {}}
                                for intent, goal in requests]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})

    monkeypatch.setattr(main, "model_connection", lambda: ModelConnection(
        httpx.AsyncClient(base_url="https://model.invalid/", transport=httpx.MockTransport(completion)),
        "test", "mock",
    ))
    monkeypatch.setitem(main.app.state._state, "dialogue_states", DialogueStateStore())
    return TestClient(main.app), calls


def send(client, text, token="demo-a"):
    response = client.post("/api/chat", json={"text": text},
                           headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert len({event["turn_id"] for event in events}) == 1
    return events[-1]


@pytest.mark.parametrize("token,amount", [("demo-a", 0), ("demo-b", 30000), ("demo-missing", None)])
def test_money_followup_reads_verified_balance_without_second_model_call(conversation, token, amount):
    client, calls = conversation
    assert send(client, "Сколько осталось?", token)["message"] == "Деньги или гигабайты?"
    result = send(client, "Деньги", token)
    assert result["cards"][0]["amount_kopecks"] == amount
    assert calls == ["Сколько осталось?"]
    assert send(client, "Деньги", token)["cards"] == []
    assert calls == ["Сколько осталось?", "Деньги"]


def test_package_followup_reports_unconfirmed_units_and_consumes_question(conversation):
    client, calls = conversation
    send(client, "Сколько осталось?")
    result = send(client, "Гигабайты")
    assert result["decision"] == "handoff"
    assert result["cards"] == []
    assert result["message"] == "Подтверждённый остаток интернет-пакета пока недоступен."
    assert calls == ["Сколько осталось?"]
    send(client, "Гигабайты")
    assert calls[-1] == "Гигабайты"


def test_chat_does_not_offer_numbered_choices_without_mixed_session_state(conversation):
    client, calls = conversation
    result = send(client, "Баланс и интернет")

    assert result["decision"] == "clarify"
    assert result["cards"] == []
    assert result["message"] == "Какой вопрос разобрать первым?"
    assert calls == ["Баланс и интернет"]


@pytest.mark.parametrize("new_topic", ["Не работает интернет", "Баланс и интернет", "Привет", "123456"])
def test_new_topic_mixed_topic_and_unrelated_reply_clear_question(conversation, new_topic):
    client, calls = conversation
    send(client, "Сколько осталось?")
    send(client, new_topic)
    assert send(client, "Деньги")["cards"] == []
    assert calls[-1] == "Деньги"


def test_other_session_cannot_consume_or_use_question(conversation):
    client, calls = conversation
    send(client, "Сколько осталось?", "demo-a")
    assert send(client, "Деньги", "demo-b")["cards"] == []
    assert send(client, "Деньги", "demo-a")["cards"][0]["amount_kopecks"] == 0
    assert calls == ["Сколько осталось?", "Деньги"]


def test_invalid_session_cannot_change_context_or_call_model(conversation):
    client, calls = conversation
    send(client, "Сколько осталось?")
    response = client.post("/api/chat", json={"text": "Деньги"},
                           headers={"Authorization": "Bearer unknown"})
    assert response.status_code == 401
    assert send(client, "Деньги")["cards"][0]["amount_kopecks"] == 0
    assert calls == ["Сколько осталось?"]


def test_stand_same_subscriber_different_tokens_have_separate_context(conversation, monkeypatch, caplog):
    client, calls = conversation
    profile_calls = []

    def profile(request):
        profile_calls.append(request)
        return httpx.Response(200, json={
            "owner": {"msisdn": "synthetic-owner"},
            "billing": {"balance": [{"sum": "12.34"}]},
        })

    monkeypatch.setenv("BILLING_MODE", "stand")
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(
        base_url=stand.STAND_URL, transport=httpx.MockTransport(profile)))
    caplog.set_level("INFO", logger=main.audit.name)
    send(client, "Сколько осталось?", "stand-first")
    assert send(client, "Деньги", "stand-second")["cards"] == []
    assert send(client, "Деньги", "stand-first")["cards"][0]["amount_kopecks"] == 1234
    assert calls == ["Сколько осталось?", "Деньги"]
    assert len(profile_calls) == 3
    assert all(r.method == "GET" and r.url.path == "/profile" for r in profile_calls)
    assert "stand-first" not in caplog.text
    assert "stand-second" not in caplog.text
    assert "synthetic-owner" not in caplog.text


def test_routing_configuration_failure_consumes_question(conversation, monkeypatch):
    client, calls = conversation
    send(client, "Сколько осталось?")
    connection = main.model_connection

    def broken():
        raise ValueError("bad configuration")

    monkeypatch.setattr(main, "model_connection", broken)
    assert send(client, "Новая тема")["code"] == "routing_unavailable"
    monkeypatch.setattr(main, "model_connection", connection)
    assert send(client, "Деньги")["cards"] == []


def test_short_answer_does_not_initialize_configured_model(conversation, monkeypatch):
    client, calls = conversation
    send(client, "Сколько осталось?")

    def forbidden():
        raise AssertionError("Short answer must not configure or call a provider")

    monkeypatch.setattr(main, "model_connection", forbidden)
    assert send(client, "Деньги")["cards"][0]["amount_kopecks"] == 0
    assert calls == ["Сколько осталось?"]

