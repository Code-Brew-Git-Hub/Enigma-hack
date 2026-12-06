import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.billing import stand
from app.contracts import PackageCard


def request_package(client, token, text="Остаток пакета"):
    response = client.post("/api/chat", json={"text": text},
                           headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [event["seq"] for event in events] == [1, 2, 3]
    assert len({event["turn_id"] for event in events}) == 1
    return events


@pytest.mark.parametrize("token,expected", [
    ("demo-package-positive", 2_500_000_000),
    ("demo-package-zero", 0),
    ("demo-missing", None),
])
def test_package_reads_current_session_and_preserves_zero_null(token, expected, caplog):
    caplog.set_level("INFO", logger=main.audit.name)
    with TestClient(main.app) as client:
        events = request_package(client, token)
    assert [e["type"] for e in events] == ["accepted", "progress", "result"]
    assert events[-1]["cards"] == [{
        "type": "package", "title": "Остаток интернет-пакета",
        "remaining_internet_bytes": expected,
    }]
    assert f"event=package_read turn_id={events[-1]['turn_id']}" in caplog.text
    assert token not in caplog.text


def test_package_followup_uses_current_session_without_model(monkeypatch):
    with TestClient(main.app) as client:
        client.post("/api/chat", json={"text": "Сколько осталось?"},
                    headers={"Authorization": "Bearer demo-package-positive"})

        def forbidden():
            raise AssertionError("Short answer reached provider configuration")

        monkeypatch.setattr(main, "model_connection", forbidden)
        result = request_package(client, "demo-package-positive", "Гигабайты")[-1]
    assert result["cards"][0]["remaining_internet_bytes"] == 2_500_000_000


@pytest.mark.parametrize("token,expected", [
    ("demo-package-positive", 2_500_000_000),
    ("demo-package-zero", 0),
    ("demo-missing", None),
])
def test_mixed_package_selection_keeps_current_session_and_skips_provider(monkeypatch, token, expected):
    with TestClient(main.app) as client:
        response = client.post("/api/chat", json={"text": "Не работает интернет и остаток пакета"},
                               headers={"Authorization": "Bearer " + token})
        assert response.status_code == 200
        prompt = [json.loads(line) for line in response.text.splitlines()][-1]
        assert "1. Проверить остаток пакета" in prompt["message"]

        def forbidden():
            raise AssertionError("Mixed package selection configured a provider")

        monkeypatch.setattr(main, "model_connection", forbidden)
        result = request_package(client, token, "1")[-1]
    assert result["cards"][0]["remaining_internet_bytes"] == expected


def test_package_read_failure_has_terminal_error_not_zero(monkeypatch):
    async def unavailable(session):
        raise OSError("private upstream failure")

    monkeypatch.setattr(main, "read_snapshot", unavailable)
    with TestClient(main.app) as client:
        events = request_package(client, "demo-package-zero")
    assert [e["type"] for e in events] == ["accepted", "progress", "error"]
    assert events[-1]["code"] == "billing_unavailable"
    assert "private upstream failure" not in json.dumps(events)


def test_package_invalid_session_stops_before_read_and_model(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid session reached reading or model")

    monkeypatch.setattr(main, "read_snapshot", forbidden)
    monkeypatch.setattr(main, "model_connection", forbidden)
    with TestClient(main.app) as client:
        response = client.post("/api/chat", json={"text": "Остаток пакета"},
                               headers={"Authorization": "Bearer invalid"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_session"


@pytest.mark.parametrize("packs", [
    [{"volume": 2.5, "unit_name": "Гб", "isServMain": True}],
    [{"volume": 0, "unit_name": "Гб", "isServMain": True}],
    [],
    [{"volume": 2, "unit_name": "Гб", "isServMain": True},
     {"volume": 3, "unit_name": "Гб", "isServMain": True}],
])
def test_unconfirmed_stand_units_never_become_displayed_bytes(monkeypatch, packs):
    calls = []

    def profile(request):
        calls.append(request)
        assert request.method == "GET" and request.url.path == "/profile"
        return httpx.Response(200, json={
            "owner": {"msisdn": "synthetic-owner"}, "billing": {"resourcePack": packs},
        })

    monkeypatch.setenv("BILLING_MODE", "stand")
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(
        base_url=stand.STAND_URL, transport=httpx.MockTransport(profile)))
    with TestClient(main.app) as client:
        result = request_package(client, "stand-synthetic")[-1]
    assert result["cards"][0]["remaining_internet_bytes"] is None
    assert len(calls) == 1


@pytest.mark.parametrize("invalid", [-1, True, 2.5, "2500000000"])
def test_package_card_rejects_non_integer_or_negative_bytes(invalid):
    with pytest.raises(ValidationError):
        PackageCard(remaining_internet_bytes=invalid)
