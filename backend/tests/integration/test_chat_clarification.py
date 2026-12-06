import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.billing import stand
from app.dialogue.intents import SCOPE_REPLIES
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
        elif text == "Два вопроса о балансе":
            requests = [("check_balance", "read"), ("check_balance", "read")]
        elif text == "Баланс и списание 79 ₽ вчера":
            content = {"requests": [
                {"intent": "check_balance", "goal": "read", "slots": {}},
                {"intent": "dispute_charge", "goal": "explain",
                 "slots": {"amount_text": "79 ₽", "date_text": "вчера"}},
            ]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})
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


def test_internet_topic_advances_the_dialogue_and_keeps_context_in_its_session(conversation):
    client, calls = conversation
    expected = "Интернет не работает или хотите проверить, сколько гигабайт осталось?"
    assert send(client, "как дела")["message"] != expected
    assert send(client, "интернет", "demo-diag-status-3")["message"] == expected
    assert send(client, "с интернетом", "demo-diag-status-3")["message"] == expected
    assert send(client, "не работает", "demo-b")["cards"] == []
    diagnosed = send(client, "не работает", "demo-diag-status-3")
    assert diagnosed["diagnosis"]["reason"] == 3
    assert diagnosed["cards"][0]["top_up_kopecks"] == 5001
    assert send(client, "Интернет", "demo-package-positive")["message"] == expected
    package = send(client, "сколько осталось", "demo-package-positive")
    assert package["cards"][0]["remaining_internet_bytes"] == 2_500_000_000
    assert calls == ["как дела", "не работает"]


def test_demo_diagnosis_profile_has_a_tariff_and_date_but_missing_data_stay_unknown(monkeypatch):
    monkeypatch.setenv("BILLING_MODE", "simulator")
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    with TestClient(main.app) as client:
        known = "demo-diag-status-3"
        assert send(client, "Мой тариф", known)["cards"][0]["name"] == "Учебный тариф"
        assert send(client, "Дата списания", known)["cards"][0]["next_billing_date"] == "2026-12-23"
        assert send(client, "Мой тариф", "demo-missing")["cards"][0]["name"] is None
        assert send(client, "Дата списания", "demo-missing")["cards"][0]["next_billing_date"] is None


def test_colloquial_internet_replies_and_an_explicit_new_topic(conversation):
    client, calls = conversation
    expected = "Интернет не работает или хотите проверить, сколько гигабайт осталось?"
    token = "demo-diag-status-3"
    assert send(client, "Привет, у нас нихуя не грузит", token)["message"] == expected
    assert send(client, "с инетом", token)["message"] == expected
    result = send(client, "не работает я же сказал выше", token)
    assert result["diagnosis"]["reason"] == 3
    assert send(client, "с интернетом", token)["message"] == expected
    assert send(client, "гигабайты давай", token)["cards"][0]["remaining_internet_bytes"] == 0
    assert send(client, "с интернетом", token)["message"] == expected
    send(client, "не работает приложение банка", token)
    assert calls == ["не работает приложение банка"]


def test_scope_and_roaming_followup_stay_bound_to_the_conversation(monkeypatch):
    seen = []

    def completion(request):
        instructions, reply = json.loads(request.content)["messages"]
        text = reply["content"]
        roaming_context = "тема предыдущего сообщения — роуминг" in instructions["content"]
        seen.append((text, roaming_context))
        if text == "Посоветуй фильм":
            intents = [("unknown", "out_of_scope", {"service_text": ""})]
        elif text == "Погода и мой баланс":
            intents = [("unknown", "out_of_scope", {}), ("check_balance", "read", {})]
        elif text == "Сколько стоит роуминг?":
            intents = [("roaming", "lookup", {})]
        elif text == "А в Турции?" and roaming_context:
            intents = [("roaming", "lookup", {"country_text": "Турции"})]
        else:
            intents = [("unknown", "clarify", {})]
        body = {"requests": [{"intent": intent, "goal": goal, "slots": slots}
                             for intent, goal, slots in intents], "scope_reply": SCOPE_REPLIES[1]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}]})

    monkeypatch.setattr(main, "model_connection", lambda: ModelConnection(
        httpx.AsyncClient(base_url="https://model.invalid/", transport=httpx.MockTransport(completion)),
        "test", "mock",
    ))

    def ask(client, thread, text):
        response = client.post("/api/chat", json={"conversation_id": str(thread), "text": text},
                               headers={"Authorization": "Bearer demo-a"})
        return json.loads(response.text.splitlines()[-1])

    with TestClient(main.app) as client:
        thread, another = uuid4(), uuid4()
        assert ask(client, thread, "Посоветуй фильм")["message"] == SCOPE_REPLIES[1]
        assert ask(client, thread, "Помогите")["message"] != SCOPE_REPLIES[1]
        assert ask(client, thread, "Погода и мой баланс")["cards"][0]["type"] == "balance"
        assert ask(client, thread, "Сколько стоит роуминг?")["message"] == "О какой стране хотите узнать?"
        assert "роуминге" not in ask(client, another, "А в Турции?")["message"]
        assert "«Турции»" in ask(client, thread, "А в Турции?")["message"]
        ask(client, thread, "Посоветуй фильм")
        assert "роуминге" not in ask(client, thread, "А в Турции?")["message"]

    assert [flag for text, flag in seen if text == "А в Турции?"] == [False, True, False]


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
    assert result["decision"] == "self"
    assert result["cards"] == [{"type": "package", "title": "Остаток интернет-пакета", "remaining_internet_bytes": None}]
    assert calls == ["Сколько осталось?"]
    send(client, "Гигабайты")
    assert calls[-1] == "Гигабайты"


def test_chat_offers_numbered_choices_and_executes_selected_question_once(conversation):
    client, calls = conversation
    result = send(client, "Баланс и интернет")

    assert result["decision"] == "clarify"
    assert result["cards"] == []
    assert result["message"] == (
        "Какой вопрос разобрать первым? Ответьте номером.\n"
        "1. Проверить баланс\n2. Проверить, почему пропал интернет"
    )
    assert send(client, "первый")["cards"][0]["amount_kopecks"] == 0
    assert calls == ["Баланс и интернет"]
    assert send(client, "первый")["cards"] == []
    assert calls == ["Баланс и интернет", "первый"]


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


def test_mixed_selection_and_invalid_ordinal_do_not_initialize_provider(conversation, monkeypatch):
    client, calls = conversation
    prompt = send(client, "Баланс и интернет")["message"]

    def forbidden():
        raise AssertionError("A pending ordinal must not initialize a provider")

    monkeypatch.setattr(main, "model_connection", forbidden)
    assert send(client, "3")["message"] == prompt
    assert "diagnosis" in send(client, "2")
    assert calls == ["Баланс и интернет"]


def test_mixed_selection_preserves_validated_charge_parameters(conversation, monkeypatch):
    client, calls = conversation
    send(client, "Баланс и списание 79 ₽ вчера", "demo-charge")
    monkeypatch.setattr(main, "model_connection", lambda: pytest.fail("Selection called provider"))
    result = send(client, "второй", "demo-charge")
    assert result["charge"]["status"] == "choose_operation"
    assert len(result["charge"]["choices"]) == 2
    assert {row["amount_kopecks"] for row in result["charge"]["choices"]} == {7900}
    assert calls == ["Баланс и списание 79 ₽ вчера"]


def test_mixed_context_isolated_from_other_and_invalid_sessions(conversation):
    client, calls = conversation
    send(client, "Баланс и интернет", "demo-a")
    assert send(client, "1", "demo-b")["cards"] == []
    response = client.post("/api/chat", json={"text": "1"},
                           headers={"Authorization": "Bearer unknown"})
    assert response.status_code == 401
    assert send(client, "1", "demo-a")["cards"][0]["amount_kopecks"] == 0
    assert calls == ["Баланс и интернет", "1"]


@pytest.mark.parametrize("new_topic", ["Не работает интернет", "Привет", "Сколько осталось?", "123456"])
def test_mixed_context_cleared_by_new_topic_or_unrelated_reply(conversation, new_topic):
    client, calls = conversation
    send(client, "Баланс и интернет")
    send(client, new_topic)
    assert send(client, "1")["cards"] == []
    assert calls[-1] == "1"


def test_mixed_context_expires_before_selection(conversation, monkeypatch):
    client, calls = conversation
    now = [0]
    monkeypatch.setitem(main.app.state._state, "dialogue_states", DialogueStateStore(clock=lambda: now[0]))
    send(client, "Баланс и интернет")
    now[0] = 300
    assert send(client, "1")["cards"] == []
    assert calls == ["Баланс и интернет", "1"]


def test_mixed_question_with_duplicate_labels_does_not_enable_ordinal(conversation):
    client, calls = conversation
    prompt = send(client, "Два вопроса о балансе")["message"]
    assert "Ответьте номером" not in prompt
    assert send(client, "1")["cards"] == []
    assert calls == ["Два вопроса о балансе", "1"]


def test_changed_verified_stand_subject_discards_mixed_context(conversation, monkeypatch):
    client, calls = conversation
    identity = ["synthetic-A"]

    def profile(request):
        assert request.method == "GET" and request.url.path == "/profile"
        return httpx.Response(200, json={"owner": {"msisdn": identity[0]},
                                        "billing": {"balance": [{"sum": "12.34"}]}})

    monkeypatch.setenv("BILLING_MODE", "stand")
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(
        base_url=stand.STAND_URL, transport=httpx.MockTransport(profile)))
    send(client, "Баланс и интернет", "same-stand-token")
    identity[0] = "synthetic-B"
    assert send(client, "1", "same-stand-token")["cards"] == []
    identity[0] = "synthetic-A"
    assert send(client, "1", "same-stand-token")["cards"] == []
    assert calls == ["Баланс и интернет", "1", "1"]

