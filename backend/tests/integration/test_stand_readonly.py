import json
import asyncio
from uuid import uuid4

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


@pytest.mark.parametrize(("remaining", "active", "expected_reason", "expected_offers"), [
    (0, (1244,), 4, [("Перезагрузка тарифа", "activate", 31300), ("3 ГБ", "activate", 18700)]),
    (1, (), 6, [("Мобильный интернет", "activate", 0)]),
    (1, (1244, 2027), 7, [("Доступный интернет", "deactivate", 0)]),
    (1, (1244,), 8, []),
])
def test_diagnosis_shows_only_applicable_catalog_offers(monkeypatch, tmp_path, remaining, active,
                                                       expected_reason, expected_offers):
    source = profile(status=0)
    source["billing"]["resourcePack"][0]["volume"] = remaining
    source["billing"]["services"]["service"] = [
        {"id": service_id, "is_blocked": False} for service_id in active
    ]
    source["available_services"] = [
        {"id": service_id, "name": name, "price_rub": price, "period": "разово",
         "conditions": "Условия из каталога", "is_active": service_id in active,
         "can_activate": True, "can_deactivate": can_deactivate}
        for service_id, name, price, can_deactivate in (
            (1249, "Перезагрузка тарифа", 313, False),
            (1740, "3 ГБ", 187, False),
            (1244, "Мобильный интернет", 0, False),
            (2027, "Доступный интернет", 0, True),
        )
    ]
    calls = []

    def handle(request):
        calls.append((request.method, request.url.path))
        assert request.method == "GET" and request.url.path == "/profile"
        return httpx.Response(200, json=source)

    monkeypatch.setenv("ENIGMA_STATE_DB", str(tmp_path / "offers.sqlite3"))
    setup_stand(monkeypatch, handle)
    conversation = str(uuid4())
    with TestClient(main.app) as client:
        headers = {"Authorization": "Bearer stand-a", "X-Conversation-ID": conversation}
        response = client.post("/api/chat", json={"text": "Не работает интернет",
                                                  "conversation_id": conversation}, headers=headers)
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        assert [event["type"] for event in events] == ["accepted", "progress", "result"]
        diagnosis, *offers = events[-1]["cards"]
        assert diagnosis["reason"] == expected_reason
        assert [(card["name"], card["action"], card["price_kopecks"]) for card in offers] == expected_offers
        for card in offers:
            offer_status = client.get(f"/api/offers/{card['offer_id']}", headers=headers)
            assert offer_status.status_code == 200
            assert offer_status.json()["status"] == "offered"
        if expected_reason != 8:
            source["available_services"] = []
            response = client.post("/api/chat", json={"text": "Не работает интернет",
                                                      "conversation_id": conversation}, headers=headers)
            result = json.loads(response.text.splitlines()[-1])
            assert len(result["cards"]) == 1
            assert "нет подтверждённых предложений" in result["cards"][0]["next_step_text"]
    assert calls == [("GET", "/profile")] * (1 + len(expected_offers) + (expected_reason != 8))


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


def test_shared_connection_never_caches_profiles_or_borrows_another_token(monkeypatch):
    connections = []
    tokens = []

    def handle(request):
        token = request.headers["authorization"]
        tokens.append(token)
        assert request.method == "GET" and request.url.path == "/profile"
        if token == "Bearer expired":
            return httpx.Response(401, json={"code": 10121})
        return httpx.Response(200, json=profile("300" if token == "Bearer stand-a" else "310"))

    setup_stand(monkeypatch, handle)

    def factory():
        connection = httpx.AsyncClient(base_url=stand.STAND_URL, transport=httpx.MockTransport(handle))
        connections.append(connection)
        return connection

    monkeypatch.setattr(stand, "client", factory)
    with TestClient(main.app) as client:
        for token, expected in (("stand-a", 30000), ("stand-b", 31000), ("expired", None), ("stand-a", 30000)):
            response = client.post("/api/chat", json={"text": "баланс"},
                                   headers={"Authorization": "Bearer " + token})
            if expected is None:
                assert response.status_code == 401
            else:
                assert json.loads(response.text.splitlines()[-1])["cards"][0]["amount_kopecks"] == expected
        assert len(connections) == 1
        assert "authorization" not in connections[0].headers
    assert connections[0].is_closed
    assert tokens == ["Bearer stand-a", "Bearer stand-b", "Bearer expired", "Bearer stand-a"]
    assert main.app.state.stand_connection is None


@pytest.mark.parametrize("failure", ["timeout", "bad-json", "too-large"])
def test_read_failure_returns_safe_503_without_retry(monkeypatch, failure, caplog):
    calls = []

    def handle(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("sensitive-provider-data", request=request)
        if failure == "bad-json":
            return httpx.Response(200, content=b"not-json")
        return httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1))

    setup_stand(monkeypatch, handle)
    with TestClient(main.app) as client:
        response = client.post("/api/chat", json={"text": "баланс"},
                               headers={"Authorization": "Bearer stand-test"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "billing_unavailable"
    assert "sensitive-provider-data" not in response.text
    assert len(calls) == 1
    expected_reason = {"timeout": "timeout", "bad-json": "invalid_profile", "too-large": "response_too_large"}[failure]
    assert f"reason={expected_reason}" in caplog.text
    assert "sensitive-provider-data" not in caplog.text


def test_partial_profile_keeps_unknown_balance_and_missing_status(monkeypatch):
    partial = profile(balance=None, status=None)
    setup_stand(monkeypatch, lambda request: httpx.Response(200, json=partial))
    with TestClient(main.app) as client:
        balance = client.post("/api/chat", json={"text": "баланс"}, headers={"Authorization": "Bearer stand-test"})
        assert json.loads(balance.text.splitlines()[-1])["cards"][0]["amount_kopecks"] is None
        diagnosis = client.post("/api/chat", json={"text": "Не работает интернет"},
                                headers={"Authorization": "Bearer stand-test"})
    result = json.loads(diagnosis.text.splitlines()[-1])
    assert result["diagnosis"]["reason"] is None
    assert result["diagnosis"]["top_up_kopecks"] is None
    assert result["diagnosis"]["missing_fact"] == "billing_status"
    assert result["cards"][0]["top_up_kopecks"] is None


def test_concurrent_requests_on_one_connection_keep_their_own_tokens():
    seen = []

    async def handle(request):
        token = request.headers["authorization"]
        await asyncio.sleep(.01)
        seen.append(token)
        return httpx.Response(200, json=profile("300" if token == "Bearer stand-a" else "310"))

    async def run():
        async with httpx.AsyncClient(base_url=stand.STAND_URL, transport=httpx.MockTransport(handle)) as connection:
            first, second = await asyncio.gather(
                stand.resolve("Bearer stand-a", connection=connection),
                stand.resolve("Bearer stand-b", connection=connection))
            assert first.snapshot.balance_kopecks == 30000
            assert second.snapshot.balance_kopecks == 31000
            assert "authorization" not in connection.headers

    asyncio.run(run())
    assert sorted(seen) == ["Bearer stand-a", "Bearer stand-b"]


def test_stand_connection_does_not_store_or_forward_subscriber_cookies(monkeypatch):
    original = httpx.AsyncClient
    requests = []

    def handle(request):
        requests.append(request)
        assert "cookie" not in request.headers
        return httpx.Response(200, json=profile(), headers={"Set-Cookie": "subscriber=private-first-session; Path=/"})

    def mock_network(**kwargs):
        return original(**kwargs, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(stand.httpx, "AsyncClient", mock_network)

    async def run():
        async with stand.client() as connection:
            await stand.resolve("Bearer stand-a", connection=connection)
            await stand.resolve("Bearer stand-b", connection=connection)
            assert not list(connection.cookies.jar)

    asyncio.run(run())
    assert len(requests) == 2
