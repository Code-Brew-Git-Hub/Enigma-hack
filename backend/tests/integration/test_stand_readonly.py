import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.billing import stand


def profile(balance="300.00", status=3):
    return {
        "owner": {"msisdn": "synthetic-owner"}, "regional_restriction": False,
        "billing": {"balance": [{"sum": balance}],
                    "resourcePack": [{"volume": 0, "unit_name": "Гб", "isServMain": True}],
                    "services": {"service": [{"id": 1244, "is_blocked": False}], "ownTariffService": []}},
        "roaming": {"status_id": status, "charge_date": "2026-12-10",
                    "tariff": {"constructor": {"abon": "350"}}},
    }


def setup_stand(monkeypatch, handler):
    monkeypatch.setenv("BILLING_MODE", "stand")
    for key in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(
        base_url=stand.STAND_URL, transport=httpx.MockTransport(handler)))


def test_stand_chat_is_readonly_isolated_and_correlated(monkeypatch, caplog):
    calls = []

    def handle(request):
        calls.append(request)
        assert request.method == "GET" and request.url.path == "/profile"
        assert request.url.query == b""
        assert not request.content
        return httpx.Response(200, json=profile(
            "300.00" if request.headers["authorization"] == "Bearer stand-a" else "310.00"))

    setup_stand(monkeypatch, handle)
    caplog.set_level("INFO", logger=main.audit.name)
    for token, amount in (("stand-a", 5001), ("stand-b", 4001)):
        response = TestClient(main.app).post("/api/chat", json={"text": "Не работает интернет"},
                                             headers={"Authorization": "Bearer " + token})
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        result = events[-1]
        assert result["mode"] == "stand"
        assert result["diagnosis"]["top_up_kopecks"] == amount
        assert result["cards"][0]["top_up_kopecks"] == amount
        assert len(result["cards"]) == 1
        assert {event["turn_id"] for event in events} == {result["turn_id"]}
        assert f"event=diagnosis_calculated turn_id={result['turn_id']}" in caplog.text
        assert token not in caplog.text
    assert len(calls) == 2
    assert "synthetic-owner" not in caplog.text


@pytest.mark.parametrize("status,expected", [(401, 401), (403, 401), (302, 503), (500, 503)])
def test_profile_failure_stops_before_model_and_never_uses_simulator(monkeypatch, status, expected):
    setup_stand(monkeypatch, lambda request: httpx.Response(status, json={"message": "private provider error"}))

    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid session reached model/simulator")

    monkeypatch.setattr(main, "model_connection", forbidden)
    monkeypatch.setattr(main, "resolve_demo_session", forbidden)
    response = TestClient(main.app).post("/api/chat", json={"text": "баланс"},
                                         headers={"Authorization": "Bearer stand-test"})
    assert response.status_code == expected
    assert "private provider error" not in response.text


@pytest.mark.parametrize("token", [None, "demo-a", "invalid whitespace"])
def test_missing_or_demo_tokens_do_not_call_stand(monkeypatch, token):
    def forbidden(request):
        raise AssertionError("Unusable token reached stand")

    setup_stand(monkeypatch, forbidden)
    headers = {} if token is None else {"Authorization": "Bearer " + token}
    assert TestClient(main.app).post("/api/chat", json={"text": "баланс"}, headers=headers).status_code == 401


def test_unknown_mode_is_not_a_demo_fallback(monkeypatch):
    monkeypatch.setenv("BILLING_MODE", "typo")
    assert TestClient(main.app).post("/api/chat", json={"text": "баланс"},
                                    headers={"Authorization": "Bearer demo-a"}).status_code == 503


def test_mapping_follows_participant_contract_and_preserves_unknowns():
    value = profile()
    value["billing"]["balance"].append({"sum": "-10.01"})
    snapshot = stand.normalize(value)
    assert snapshot.balance_kopecks == 28999
    assert snapshot.subscription_fee_kopecks == 35000
    assert snapshot.remaining_internet_bytes == 0
    assert snapshot.service_list_complete
    assert snapshot.billing_status == 3
    value["roaming"].pop("status_id")
    assert stand.normalize(value).billing_status == 0
    value["roaming"]["status_id"] = None
    assert stand.normalize(value).billing_status is None
    value["billing"]["services"].pop("ownTariffService")
    assert not stand.normalize(value).service_list_complete
    value["billing"]["balance"][0]["sum"] = "0.001"
    assert stand.normalize(value).balance_kopecks is None
    assert stand.normalize({}).allowlist_restriction_active is None


@pytest.mark.parametrize("value", [True, "NaN", "Infinity", "bad", "1.001", "99999999999999999999", "1e1000000"])
def test_money_never_guesses_or_rounds(value):
    assert stand.money(value, "rub") is None


def test_malformed_profile_is_an_explicit_unavailable_result(monkeypatch):
    setup_stand(monkeypatch, lambda request: httpx.Response(200, json={"owner": {}}))
    response = TestClient(main.app).post("/api/chat", json={"text": "баланс"},
                                         headers={"Authorization": "Bearer stand-test"})
    assert response.status_code == 503
