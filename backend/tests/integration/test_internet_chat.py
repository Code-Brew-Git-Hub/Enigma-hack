import json

from fastapi.testclient import TestClient

from app import main
from app.rules.internet import diagnose_internet


def test_chat_calculates_diagnosis_from_the_current_sessions_snapshot(monkeypatch, caplog):
    calls = []

    def track_rules(snapshot):
        calls.append(snapshot)
        return diagnose_internet(snapshot)

    monkeypatch.setattr(main, "diagnose_internet", track_rules)
    caplog.set_level("INFO", logger=main.audit.name)
    client = TestClient(main.app)
    cases = (
        ("demo-diag-status-3", "Не работает интернет", 30_000, 3, 5001, "50,01 ₽"),
        ("demo-diag-balance-310", "Не работает интернет", 31_000, 3, 4001, "40,01 ₽"),
        ("demo-diag-status-null", "Не работает интернет", 30_000, None, None, None),
        ("demo-diag-status-3", "Привет, инет с утра не грузит!", 30_000, 3, 5001, "50,01 ₽"),
    )
    for token, text, balance, status, amount, formatted_amount in cases:
        response = client.post(
            "/api/chat",
            headers={"Authorization": f"Bearer {token}"},
            json={"text": text},
        )
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/x-ndjson"
        events = [json.loads(line) for line in response.text.splitlines()]
        assert [event["type"] for event in events] == ["accepted", "progress", "result"]
        assert [event["seq"] for event in events] == [1, 2, 3]
        result = events[-1]
        turn_id = result["turn_id"]
        assert {event["turn_id"] for event in events} == {turn_id}
        assert result["mode"] == "simulator"
        assert len(result["cards"]) == 1
        card = result["cards"][0]
        diagnosis = result["diagnosis"]
        facts = {fact["field"]: fact["value"] for fact in diagnosis["checked_facts"]}
        assert calls[-1].balance_kopecks == balance
        assert calls[-1].billing_status == status
        assert card["type"] == "diagnosis"
        assert card["reason"] == diagnosis["reason"] == (3 if status == 3 else None)
        assert card["top_up_kopecks"] == diagnosis["top_up_kopecks"] == amount
        if formatted_amount is not None:
            assert diagnosis["next_step"] == "top_up_then_toggle_airplane_mode"
            assert diagnosis["missing_fact"] is None
            assert facts["balance_kopecks"] == balance
            assert facts["subscription_fee_kopecks"] == 35_000
            assert formatted_amount in card["next_step_text"]
        else:
            assert diagnosis["next_step"] is None
            assert diagnosis["missing_fact"] == "billing_status"
            assert "₽" not in card["next_step_text"]
        assert f"event=billing_snapshot_read turn_id={turn_id}" in caplog.text
        assert f"event=diagnosis_calculated turn_id={turn_id}" in caplog.text
        assert token not in caplog.text

    assert len(calls) == len(cases)
    assert calls[0].model_dump(exclude={"balance_kopecks"}) == calls[1].model_dump(
        exclude={"balance_kopecks"}
    )
    assert calls[0].model_dump(exclude={"billing_status"}) == calls[2].model_dump(
        exclude={"billing_status"}
    )


def test_diagnosis_read_failure_ends_the_turn_without_calculating(monkeypatch):
    async def unavailable_snapshot(session):
        raise OSError("Simulator unavailable")

    def unexpected_diagnosis(snapshot):
        raise AssertionError("Rules ran without a snapshot")

    monkeypatch.setattr(main, "read_snapshot", unavailable_snapshot)
    monkeypatch.setattr(main, "diagnose_internet", unexpected_diagnosis)
    response = TestClient(main.app).post(
        "/api/chat",
        headers={"Authorization": "Bearer demo-diag-status-3"},
        json={"text": "Не работает интернет"},
    )
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [event["type"] for event in events] == ["accepted", "progress", "error"]
    assert events[-1]["code"] == "billing_unavailable"
