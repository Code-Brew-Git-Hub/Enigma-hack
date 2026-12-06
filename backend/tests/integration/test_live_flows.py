import asyncio
import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, operations
from app.billing import stand
from app.contracts import BillingSnapshot


def profile():
    return {"owner": {"msisdn": "synthetic-owner"},
            "billing": {"tariff": {"tariffPlan": {"name": "Тестовый тариф"}},
                        "balance": [{"sum": "300"}],
                        "resourcePack": [{"isServMain": True, "unit_name": "Гб", "volume": "22.800000001"}]},
            "roaming": {"tariff": {"constructor": {"abon": "313"}}, "charge_date": "2026-12-23"},
            "detalization": {"operations": [
                {"date": "2026-11-23T00:00:00", "type": "fee", "name": "Абонплата", "price": 313},
                {"date": "2026-11-23T09:00:00", "type": "call", "number": "89000000000", "price": 13}]},
            "available_services": [{"id": 1740, "name": "3 ГБ", "price_rub": 230,
                                    "period": "разово", "conditions": "До конца периода", "is_active": False,
                                    "can_activate": True, "can_deactivate": False}]}


@pytest.fixture
def live(monkeypatch):
    calls = []
    data = profile()
    behavior = {"check": "ok", "confirm": "ok", "handoff": "ok"}

    def handle(request):
        calls.append(request)
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "stand-a"})
        if request.headers.get("authorization") not in ("Bearer stand-a", "Bearer stand-b"):
            return httpx.Response(401)
        if request.url.path == "/profile":
            result = json.loads(json.dumps(data))
            result["owner"]["msisdn"] = request.headers["authorization"]
            return httpx.Response(200, json=result)
        phase = {"/services/check": "check", "/services/confirm": "confirm", "/handoff": "handoff"}[request.url.path]
        outcome = behavior[phase]
        if outcome == "timeout":
            raise httpx.ReadTimeout("sensitive provider message")
        if outcome == "bad_schema":
            return httpx.Response(200, json={"message": "ok"})
        if outcome == "blank_receipt":
            return httpx.Response(200, json={"ticket_id": "  "})
        if phase == "check":
            if outcome == "insufficient_balance":
                return httpx.Response(400, json={"code": 10202})
            return httpx.Response(200, json={"query_id": "synthetic-query"})
        if phase == "confirm":
            codes = {"invalid_code": 10213, "code_expired": 10211, "attempts_exhausted": 10212}
            if outcome in codes:
                return httpx.Response(400, json={"code": codes[outcome]})
            return httpx.Response(200, json={"ok": True, "message": "Изменение принято."})
        return httpx.Response(200, json={"ticket_id": "synthetic-receipt"})

    monkeypatch.setenv("BILLING_MODE", "stand")
    monkeypatch.setattr(stand, "client", lambda: httpx.AsyncClient(base_url=stand.STAND_URL, transport=httpx.MockTransport(handle)))
    with TestClient(main.app) as client:
        yield client, data, calls, behavior


def headers(conversation, token="stand-a"):
    return {"Authorization": "Bearer " + token, "X-Conversation-ID": str(conversation)}


def chat(client, text, conversation, token="stand-a"):
    response = client.post("/api/chat", json={"text": text, "conversation_id": str(conversation)}, headers=headers(conversation, token))
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert len({e["turn_id"] for e in events}) == 1
    return events[-1]


def offer(client, conversation):
    response = client.post("/api/offers", json={"service_id": 1740, "action": "activate"}, headers=headers(conversation))
    assert response.status_code == 200
    return response.json()["offer_id"]


def step(client, conversation, key, action="confirm", body=None, token="stand-a"):
    response = client.post(f"/api/offers/{key}/{action}", json=body or {}, headers=headers(conversation, token))
    assert response.status_code == 200
    return response.json()["status"]


def test_source_package_tariff_date_and_live_detail(live):
    client, _, calls, _ = live
    conversation = uuid4()
    package = chat(client, "Остаток пакета", conversation)["cards"][0]
    assert package["remaining_gigabytes"] == "22.800000001"
    assert package["remaining_internet_bytes"] is None
    tariff = chat(client, "Мой тариф", conversation)["cards"][0]
    assert tariff["name"] == "Тестовый тариф" and tariff["subscription_fee_kopecks"] == 31300
    assert chat(client, "Дата списания", conversation)["cards"][0]["next_billing_date"] == "2026-12-23"
    result = chat(client, "Почему списали 313 ₽ 2026-11-23?", conversation)
    assert result["mode"] == "stand" and result["charge"]["status"] == "matched"
    assert "313,00" in result["message"] and "Абонплата" in result["message"]
    assert result["cards"] == []
    assert all(r.method == "GET" for r in calls)


@pytest.mark.parametrize(("text", "expected"), [
    ("Баланс и дата списания", {"balance": ("amount_kopecks", 30000),
                               "billing_date": ("next_billing_date", "2026-12-23")}),
    ("Мой тариф и остаток пакета", {"tariff": ("name", "Тестовый тариф"),
                                   "package": ("remaining_gigabytes", "22.800000001")}),
])
def test_account_cards_share_one_verified_profile(live, text, expected):
    client, _, calls, _ = live
    result = chat(client, text, uuid4())

    assert result["decision"] == "self"
    cards = {card["type"]: card for card in result["cards"]}
    assert cards.keys() == expected.keys()
    assert len(result["cards"]) == len(expected)
    for kind, (field, value) in expected.items():
        assert cards[kind][field] == value
    assert [(request.method, request.url.path) for request in calls] == [("GET", "/profile")]


def test_live_choices_are_rechecked_and_isolated(live):
    client, data, _, _ = live
    conversation = uuid4()
    result = chat(client, "Почему списали 2026-11-23?", conversation)
    assert result["charge"]["status"] == "choose_operation"
    selection = {"choice_set_id": result["charge"]["choice_set_id"], "operation_id": result["charge"]["choices"][0]["id"]}
    assert "89000000000" not in json.dumps(result)
    def select(conv, token="stand-a"):
        response = client.post("/api/chat", json={"charge_selection": selection, "conversation_id": str(conv)}, headers=headers(conv, token))
        return json.loads(response.text.splitlines()[-1])["charge"]["status"]
    assert select(conversation, "stand-b") == "invalid_selection"
    assert select(uuid4()) == "invalid_selection"
    # A reordered list retains stable IDs; a changed operation does not.
    data["detalization"]["operations"].reverse()
    assert select(conversation) == "matched"
    assert select(conversation) == "invalid_selection"


@pytest.mark.parametrize("choose", [False, True])
def test_explained_service_charge_offers_deactivation_without_sending_sms(live, choose):
    client, data, calls, _ = live
    conversation = uuid4()
    data["detalization"]["operations"][0]["service_id"] = 1740
    data["available_services"][0].update(is_active=True, can_activate=False, can_deactivate=True)
    if choose:
        result = chat(client, "Почему списали 2026-11-23?", conversation)
        assert result["charge"]["status"] == "choose_operation"
        assert result["cards"] == []
        choice = next(choice for choice in result["charge"]["choices"] if choice["amount_kopecks"] == 31300)
        response = client.post("/api/chat", json={"conversation_id": str(conversation), "charge_selection": {
            "choice_set_id": result["charge"]["choice_set_id"], "operation_id": choice["id"],
        }}, headers=headers(conversation))
        result = json.loads(response.text.splitlines()[-1])
    else:
        result = chat(client, "Почему списали 313 ₽ 2026-11-23?", conversation)
    assert result["charge"]["status"] == "matched"
    assert len(result["cards"]) == 1
    card = result["cards"][0]
    assert card["type"] == "service_offer" and card["action"] == "deactivate" and card["name"] == "3 ГБ"
    assert all(r.method == "GET" for r in calls)


def test_conversation_reset_does_not_restore_A_context(live):
    client, _, _, _ = live
    first, second, third = uuid4(), uuid4(), uuid4()
    assert chat(client, "Сколько осталось?", first)["decision"] == "clarify"
    chat(client, "Мой тариф", second, "stand-b")
    assert chat(client, "Гигабайты", third)["decision"] == "clarify"
    assert chat(client, "Гигабайты", first)["cards"][0]["remaining_gigabytes"] == "22.800000001"


@pytest.mark.parametrize("value,expected", [("0", "0"), ("0.000000001", "0.000000001"), (None, None), (-1, None), (True, None), ("NaN", None), ("1e-999999", None)])
def test_package_preserves_source_unit_and_unknowns(value, expected):
    data = profile()
    data["billing"]["resourcePack"][0]["volume"] = value
    assert stand.package_gigabytes(data) == expected


def test_package_ambiguous_is_unknown():
    data = profile()
    data["billing"]["resourcePack"] *= 2
    assert stand.package_gigabytes(data) is None


def test_no_sms_before_click_and_no_change_before_code(live):
    client, _, calls, _ = live
    conversation = uuid4()
    key = offer(client, conversation)
    assert all(r.method == "GET" for r in calls)
    # Code before click cannot execute the action.
    assert step(client, conversation, key, "code", {"code": "123456"}) == "offered"
    assert step(client, conversation, key) == "code_required"
    assert step(client, conversation, key) == "code_required"
    assert [r.url.path for r in calls if r.method == "POST"] == ["/services/check"]
    assert step(client, conversation, key, "code", {"code": "123456"}) == "succeeded"
    assert step(client, conversation, key, "code", {"code": "123456"}) == "succeeded"
    assert [r.url.path for r in calls if r.method == "POST"] == ["/services/check", "/services/confirm"]
    db = operations.store()
    assert "123456" not in str(db.get(key, main.session_fingerprint("Bearer stand-a", "stand") + ":" + str(conversation)))


def test_foreign_session_and_conversation_cannot_use_offer(live):
    client, _, calls, _ = live
    conversation = uuid4()
    key = offer(client, conversation)
    for conv, token in ((uuid4(), "stand-a"), (conversation, "stand-b")):
        response = client.post(f"/api/offers/{key}/confirm", json={}, headers=headers(conv, token))
        assert response.status_code == 404
    assert not [r for r in calls if r.method == "POST"]


@pytest.mark.parametrize("phase", ["check", "confirm"])
def test_unknown_result_survives_restart_and_new_offer(live, phase):
    client, _, calls, behavior = live
    conversation = uuid4()
    key = offer(client, conversation)
    if phase == "confirm":
        assert step(client, conversation, key) == "code_required"
    behavior[phase] = "timeout"
    if phase == "check":
        assert step(client, conversation, key) == "sms_unknown"
    else:
        assert step(client, conversation, key, "code", {"code": "123456"}) == "confirmation_unknown"
    count = len([r for r in calls if r.method == "POST"])
    # Each call reopens SQLite, equivalent to reconstructing the store after a restart.
    operations.store()
    step(client, conversation, key)
    third = uuid4()
    new_key = offer(client, third)
    assert step(client, third, new_key) == "sms_unknown"
    assert len([r for r in calls if r.method == "POST"]) == count


@pytest.mark.parametrize("final_outcome", ["code_expired", "attempts_exhausted"])
def test_wrong_code_expiry_cancellation_and_changed_terms(live, final_outcome):
    client, data, calls, behavior = live
    conversation = uuid4()
    key = offer(client, conversation)
    data["available_services"][0]["price_rub"] = 231
    assert step(client, conversation, key) == "terms_changed"
    assert not [r for r in calls if r.method == "POST"]
    key = offer(client, conversation)
    assert step(client, conversation, key) == "code_required"
    behavior["confirm"] = "invalid_code"
    assert step(client, conversation, key, "code", {"code": "000000"}) == "invalid_code"
    behavior["confirm"] = final_outcome
    assert step(client, conversation, key, "code", {"code": "111111"}) == "expired"
    key = offer(client, conversation)
    assert step(client, conversation, key, "cancel") == "cancelled"
    assert step(client, conversation, key) == "cancelled"


def test_confirmed_refusal_to_send_sms_releases_the_next_offer(live):
    client, _, calls, behavior = live
    conversation = uuid4()
    behavior["check"] = "insufficient_balance"
    assert step(client, conversation, offer(client, conversation)) == "rejected"
    behavior["check"] = "ok"
    assert step(client, conversation, offer(client, conversation)) == "code_required"
    assert [r.url.path for r in calls if r.method == "POST"] == ["/services/check", "/services/check"]


def test_handoff_requires_click_and_replays_across_reset(live):
    client, _, calls, _ = live
    conversation = uuid4()
    card = chat(client, "Передать оператору", conversation)["cards"][0]
    assert card["type"] == "handoff_offer"
    assert card["summary"] == "Тема обращения — обсудить вопрос с оператором."
    assert not [r for r in calls if r.method == "POST"]
    def send(conv, key):
        response = client.post(f"/api/handoffs/{key}/confirm", json={}, headers=headers(conv))
        assert response.status_code == 200
        return response.json()["handoff"]
    receipt = send(conversation, card["offer_id"])
    assert receipt == {"status": "accepted", "id": "synthetic-receipt"}
    other = uuid4()
    new_card = chat(client, "Передать оператору", other)["cards"][0]
    assert send(other, new_card["offer_id"]) == receipt
    [request] = [r for r in calls if r.url.path == "/handoff"]
    assert json.loads(request.content) == {
        "summary": card["summary"],
        "question": "Передать оператору",
        "checked": [],
        "intent": "unknown",
    }


def test_updated_summary_reuses_existing_unknown_receipt(monkeypatch, tmp_path):
    monkeypatch.setenv("ENIGMA_STATE_DB", str(tmp_path / "operations.sqlite3"))
    session = stand.StandSession("synthetic-owner", BillingSnapshot())
    legacy = {"summary": "Нужна помощь оператора.", "question": "Хочу сменить тариф.",
              "checked": [], "intent": "change_tariff"}
    calls = []

    async def timeout(session, path, payload):
        calls.append(path)
        raise httpx.ReadTimeout("Synthetic timeout")

    monkeypatch.setattr(operations, "post", timeout)

    async def deliver_twice():
        old = await operations.deliver(session, legacy, offer_id="old")
        new = await operations.deliver(
            session, {**legacy, "summary": "Тема обращения — смена тарифа."}, offer_id="new",
        )
        return old.status, new.status

    assert asyncio.run(deliver_twice()) == ("unknown", "unknown")
    assert calls == ["/handoff"]


@pytest.mark.parametrize("outcome", ["bad_schema", "blank_receipt"])
def test_unknown_handoff_never_claims_delivery_or_retries(live, outcome):
    client, _, calls, behavior = live
    conversation = uuid4()
    behavior["handoff"] = outcome
    card = chat(client, "Передать оператору", conversation)["cards"][0]
    for _ in range(2):
        response = client.post(f"/api/handoffs/{card['offer_id']}/confirm", json={}, headers=headers(conversation))
        assert response.json()["handoff"]["status"] == "unknown"
    assert len([r for r in calls if r.url.path == "/handoff"]) == 1


@pytest.mark.parametrize("finish_first_offer", [False, True])
def test_expired_code_allows_new_offer_without_applying_old_code(live, monkeypatch, finish_first_offer):
    client, _, calls, _ = live
    clock = [operations.time()]
    monkeypatch.setattr(operations, "time", lambda: clock[0])
    old_conversation = uuid4()
    old_offer = offer(client, old_conversation)
    assert step(client, old_conversation, old_offer) == "code_required"
    clock[0] += 301
    if finish_first_offer:
        assert step(client, old_conversation, old_offer, "code", {"code": "123456"}) == "expired"
    new_conversation = uuid4()
    new_offer = offer(client, new_conversation)
    assert step(client, new_conversation, new_offer) == "code_required"
    assert step(client, old_conversation, old_offer, "code", {"code": "123456"}) == "expired"
    assert [r.url.path for r in calls if r.method == "POST"] == ["/services/check", "/services/check"]


def test_runtime_login_is_opt_in_and_secrets_stay_server_side(live, monkeypatch):
    client, _, calls, _ = live
    assert client.post("/api/session", json={"fixture": 1}).status_code == 404
    monkeypatch.setenv("ENIGMA_STAND_LOGIN", "1")
    monkeypatch.setenv("MOTIV_CLIENT_ID", "synthetic-client")
    monkeypatch.setenv("MOTIV_CLIENT_SECRET", "synthetic-secret")
    assert client.post("/api/session", json={"fixture": 1}, headers={"Origin": "https://foreign.invalid"}).status_code == 403
    response = client.post("/api/session", json={"fixture": 1})
    assert response.json() == {"token": "stand-a"}
    assert response.headers["cache-control"] == "no-store"
    assert len([r for r in calls if r.url.path == "/oauth/token"]) == 1


def test_intent_claim_is_atomic(tmp_path):
    path = tmp_path / "journal.sqlite3"
    first, second = operations.OperationStore(path), operations.OperationStore(path)
    key = first.create("owner", "service", {})
    assert first.transition(key, "owner", "offered", "unknown")
    assert not second.transition(key, "owner", "offered", "unknown")
    assert second.get(key, "owner")["state"] == "unknown"


def test_long_redacted_handoff_reuses_unknown_attempt_from_main(live):
    import hashlib

    from app.dialogue.privacy import PHONE_NUMBER, redact_sensitive_values

    client, _, calls, _ = live
    question = ("Передать оператору. " + "смскодx " * 245).strip()
    full_question = PHONE_NUMBER.sub("[скрыто]", redact_sensitive_values(question))
    assert len(question) <= 2000 < len(full_question)
    # Derive the journal key exactly as the previous main did.
    subscriber = hashlib.sha256(b"Bearer stand-a").hexdigest()[:16]
    owner = "stand:" + subscriber
    previous = {"summary": "Нужна помощь оператора.", "question": full_question,
                "checked": [], "intent": "unknown"}
    key = hashlib.sha256((owner + json.dumps(previous, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
    journal = operations.store()
    journal.create(owner, "handoff", {}, key=key)
    assert journal.transition(key, owner, "offered", "unknown")

    for _ in range(2):
        conversation = uuid4()
        card = chat(client, question, conversation)["cards"][0]
        response = client.post(f"/api/handoffs/{card['offer_id']}/confirm", json={},
                               headers=headers(conversation))
        assert response.status_code == 200
        assert response.json()["handoff"] == {"status": "unknown", "id": None}

    assert not [request for request in calls if request.url.path == "/handoff"]
