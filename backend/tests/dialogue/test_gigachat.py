import asyncio
import json
from time import time
from uuid import UUID

import httpx
import pytest

from app.dialogue.routing import route_text
from app.gigachat_client import API_URL, AUTH_URL, GigaChatAuth, GigaChatClient
from app.model_client import model_connection

KEY = "dGVzdDprZXk="  # synthetic test:key


def token_response(number):
    return httpx.Response(200, json={"access_token": f"synthetic-model-token-{number}", "expires_at": (time() + 1800) * 1000})


def completion():
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"requests": [{"intent": "check_balance", "goal": "read", "slots": {}}]})}}]})


def test_structured_request_supports_new_intents_goals_and_slots():
    def handle(request):
        body = json.loads(request.content)
        schema = body["response_format"]["schema"]["properties"]["requests"]["items"]["properties"]
        assert "roaming" in schema["intent"]["enum"]
        assert "lookup" in schema["goal"]["enum"]
        assert schema["slots"]["properties"]["country_text"]["maxLength"] == 80
        parsed_request = {"intent": "roaming", "goal": "lookup", "slots": {"country_text": "Казахстан"}}
        message = {"content": json.dumps({"requests": [parsed_request]})}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    async def run():
        async with GigaChatClient(base_url=API_URL, transport=httpx.MockTransport(handle)) as client:
            client.structured = True
            return await route_text("Роуминг: Казахстан", client=client, model="GigaChat-3-Ultra")

    route = asyncio.run(run())
    assert route.decision == "self"
    assert route.next_step == "search_kb"


def test_oauth_key_is_not_a_bearer_and_token_is_reused_between_clients():
    requests = []

    def handle(request):
        requests.append(request)
        if str(request.url) == AUTH_URL:
            assert request.headers["authorization"] == "Basic " + KEY
            assert UUID(request.headers["rquid"]).version == 4
            assert request.content == b"scope=GIGACHAT_API_PERS"
            return token_response(1)
        assert request.headers["authorization"] == "Bearer synthetic-model-token-1"
        assert KEY not in request.content.decode()
        return completion()

    async def run():
        auth = GigaChatAuth(KEY, "GIGACHAT_API_PERS")
        for _ in range(2):
            async with GigaChatClient(base_url=API_URL, auth=auth, transport=httpx.MockTransport(handle)) as client:
                client.structured = False
                route = await route_text("баланс", client=client, model="GigaChat-2")
                assert route.next_step == "read_balance"

    asyncio.run(run())
    assert [r.url.path for r in requests] == ["/api/v2/oauth", "/v1/chat/completions", "/v1/chat/completions"]


@pytest.mark.parametrize("final_status", [200, 401])
def test_expired_bearer_refreshes_once_only(final_status):
    oauth_count = 0
    chat_count = 0

    def handle(request):
        nonlocal oauth_count, chat_count
        if str(request.url) == AUTH_URL:
            oauth_count += 1
            return token_response(oauth_count)
        chat_count += 1
        if chat_count == 1 or final_status == 401:
            return httpx.Response(401)
        return completion()

    async def run():
        async with GigaChatClient(base_url=API_URL, auth=GigaChatAuth(KEY, "GIGACHAT_API_PERS"),
                                  transport=httpx.MockTransport(handle)) as client:
            client.structured = False
            return await route_text("баланс", client=client, model="GigaChat-2")

    route = asyncio.run(run())
    assert oauth_count == chat_count == 2
    assert route.next_step == ("read_balance" if final_status == 200 else "ask")


@pytest.mark.parametrize("status", [429, 500])
def test_generation_failures_are_not_retried(status):
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return token_response(1) if str(request.url) == AUTH_URL else httpx.Response(status)

    async def run():
        async with GigaChatClient(base_url=API_URL, auth=GigaChatAuth(KEY, "GIGACHAT_API_PERS"),
                                  transport=httpx.MockTransport(handle)) as client:
            client.structured = False
            return await route_text("баланс", client=client, model="GigaChat-2")

    assert asyncio.run(run()).next_step == "ask"
    assert calls == ["/api/v2/oauth", "/v1/chat/completions"]


def test_concurrent_model_calls_share_one_oauth_refresh():
    oauth_count = 0

    async def handle(request):
        nonlocal oauth_count
        if str(request.url) == AUTH_URL:
            oauth_count += 1
            await asyncio.sleep(.01)
            return token_response(oauth_count)
        return completion()

    async def run():
        async with GigaChatClient(base_url=API_URL, auth=GigaChatAuth(KEY, "GIGACHAT_API_PERS"),
                                  transport=httpx.MockTransport(handle)) as client:
            client.structured = False
            routes = await asyncio.gather(*(route_text("баланс", client=client, model="GigaChat-2") for _ in range(3)))
            assert all(route.next_step == "read_balance" for route in routes)

    asyncio.run(run())
    assert oauth_count == 1


@pytest.mark.parametrize("url", ["https://unrelated.invalid/v1/models", "http://api.giga.chat/v1/models"])
def test_credentials_cannot_be_forwarded_to_an_unapproved_destination(url):
    def forbidden(request):
        pytest.fail("No network call is allowed")

    async def run():
        async with GigaChatClient(base_url=API_URL, auth=GigaChatAuth(KEY, "GIGACHAT_API_PERS"),
                                  transport=httpx.MockTransport(forbidden)) as client:
            with pytest.raises(httpx.RequestError):
                await client.get(url)

    asyncio.run(run())


def test_selecting_gigachat_without_a_key_is_an_error_not_a_mock(monkeypatch):
    from app import gigachat_client
    monkeypatch.setenv("MODEL_PROVIDER", "gigachat")
    original_setting = gigachat_client.setting
    monkeypatch.setattr(gigachat_client, "setting", lambda name, default="": "" if name == "GIGACHAT_CREDENTIALS" else original_setting(name, default))
    with pytest.raises(ValueError):
        model_connection()


@pytest.mark.parametrize("reason", ["length", "content_filter", "blacklist"])
def test_nonfinal_or_filtered_output_is_not_accepted(reason):
    def handle(request):
        response = completion().json()
        response["choices"][0]["finish_reason"] = reason
        return httpx.Response(200, json=response)

    async def run():
        async with httpx.AsyncClient(base_url=API_URL, transport=httpx.MockTransport(handle)) as client:
            return await route_text("баланс", client=client, model="GigaChat-2")

    assert asyncio.run(run()).next_step == "ask"
