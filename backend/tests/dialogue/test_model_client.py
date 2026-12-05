import asyncio

import pytest

from app.dialogue.routing import route_text
from app.model_client import model_connection


@pytest.mark.parametrize(
    ("text", "decision", "next_step", "intents", "question"),
    [
        ("Не работает интернет", "self", "diagnose_internet", {"internet_not_working"}, None),
        ("Доброго! Инет-то с утра ваще отвалился!!!", "self", "diagnose_internet", {"internet_not_working"}, None),
        ("Скока денег осталось?", "self", "read_balance", {"check_balance"}, None),
        ("Сколько осталось?", "clarify", "ask", {"unknown"}, "Деньги или гигабайты?"),
        (
            "Инет совсем не грузит и проверь баланс",
            "clarify", "ask", {"internet_not_working", "check_balance"}, "Какой вопрос разобрать первым?",
        ),
        *[
            (text, "clarify", "ask", {"unknown"}, "С чем помочь: с интернетом, списаниями или балансом?")
            for text in ("Здрасьте", "Это Сергей", "Специалист")
        ],
    ],
)
def test_local_model_routes_through_the_production_parser(monkeypatch, text, decision, next_step, intents, question):
    for key in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    async def turn():
        model = model_connection()
        assert model.source == "mock"
        async with model.client as client:
            return await route_text(text, client=client, model=model.name)

    route = asyncio.run(turn())

    assert (route.decision, route.next_step, route.question) == (decision, next_step, question)
    assert {request.intent for request in route.requests} == intents
