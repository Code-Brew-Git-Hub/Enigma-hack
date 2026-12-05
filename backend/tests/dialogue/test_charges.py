from datetime import date
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.dialogue.charges import ChargeOperation, ChargePeriod, build_charge_reply, resolve_charge_period


TODAY = date(2026, 12, 5)
YESTERDAY = date(2026, 12, 4)
DAY_BEFORE = date(2026, 12, 3)


@pytest.fixture
def charges():
    fixture = json.loads((Path(__file__).parent / "fixtures" / "charges_synthetic.json").read_text(encoding="utf-8"))
    assert fixture["source"].startswith("synthetic fixture")
    return [ChargeOperation.model_validate_json(json.dumps(row)) for row in fixture["operations"]]


@pytest.mark.parametrize(
    ("text", "period"),
    [
        ("сегодня", ChargePeriod(TODAY, TODAY)),
        ("сегодняшнего", ChargePeriod(TODAY, TODAY)),
        ("за вчера", ChargePeriod(YESTERDAY, YESTERDAY)),
        ("Вчерашнее", ChargePeriod(YESTERDAY, YESTERDAY)),
        ("позавчера", ChargePeriod(DAY_BEFORE, DAY_BEFORE)),
        ("позавчерашние", ChargePeriod(DAY_BEFORE, DAY_BEFORE)),
        ("04.12.2026", ChargePeriod(YESTERDAY, YESTERDAY)),
        ("2026-12-04", ChargePeriod(YESTERDAY, YESTERDAY)),
        ("с 03.12.2026 по 05.12.2026 включительно", ChargePeriod(DAY_BEFORE, TODAY)),
        ("с 2026-12-05 по 2026-12-03", None),
        ("31.11.2026", None),
        ("2026-12-06", None),
        ("12 ноября", None),
        (None, None),
    ],
)
def test_period_uses_the_billing_calendar(text, period):
    assert resolve_charge_period(text, today=TODAY) == period


def test_ambiguous_amount_offers_both_verified_choices(charges):
    period = ChargePeriod(YESTERDAY, YESTERDAY)
    reply = build_charge_reply(period, charges, amount_text="79 ₽")

    assert reply.status == "choose_operation"
    assert reply.operation is None
    assert {choice.id for choice in reply.choices} == {"synthetic-film", "synthetic-music"}

    chosen = build_charge_reply(period, charges, amount_text="79 ₽", selected_id="synthetic-music")
    assert chosen.status == "matched"
    assert chosen.operation is not None and chosen.operation.service_name == "Музыка"
    assert chosen.message == "04.12.2026 списано 79,00 ₽. Назначение операции — подписка Музыка."


def test_relative_day_from_charge_wording_reaches_operation_selection(charges):
    period = resolve_charge_period("вчерашнее", today=TODAY)
    reply = build_charge_reply(period, charges, amount_text="79 ₽")

    assert reply.status == "choose_operation"
    assert {charge.id for charge in reply.choices} == {"synthetic-film", "synthetic-music"}


@pytest.mark.parametrize("selected_id", ["synthetic-package", "id-from-another-session"])
def test_selection_must_belong_to_current_matching_operations(charges, selected_id):
    reply = build_charge_reply(ChargePeriod(YESTERDAY, YESTERDAY), charges, selected_id=selected_id)

    assert reply.status == "invalid_selection"
    assert reply.operation is None
    assert selected_id not in {choice.id for choice in reply.choices}


def test_duplicates_are_never_silently_selected(charges):
    first = charges[0]
    reply = build_charge_reply(ChargePeriod(YESTERDAY, YESTERDAY), [first, first], selected_id=first.id)

    assert reply.status == "invalid_selection"
    assert reply.operation is None


@pytest.mark.parametrize("operation_ids", [(), ("synthetic-package",), ("synthetic-music",)])
def test_stale_selection_is_reported_when_refreshed_matches_are_empty(charges, operation_ids):
    remaining = [charge for charge in charges if charge.id in operation_ids]
    reply = build_charge_reply(
        ChargePeriod(YESTERDAY, YESTERDAY), remaining, amount_text="100 ₽", selected_id="vanished-id",
    )

    assert reply.status == "invalid_selection"
    assert reply.operation is None
    assert reply.choices == ()
    assert "Запросите списания" in reply.message


def test_empty_period_missing_amount_and_failed_read_are_distinct(charges):
    assert build_charge_reply(ChargePeriod(TODAY, TODAY), charges).status == "empty_period"
    assert build_charge_reply(ChargePeriod(YESTERDAY, YESTERDAY), []).status == "empty_period"
    assert build_charge_reply(ChargePeriod(YESTERDAY, YESTERDAY), charges, amount_text="100р").status == "not_found"
    failed = build_charge_reply(ChargePeriod(YESTERDAY, YESTERDAY), None)
    assert failed.status == "unavailable"
    assert "Не удалось получить детализацию" in failed.message


def test_source_amount_and_fraction_are_used_without_rounding(charges):
    period = ChargePeriod(DAY_BEFORE, YESTERDAY)
    reply = build_charge_reply(period, charges, amount_text="−129,50 руб.")

    assert reply.status == "matched"
    assert reply.operation is not None and reply.operation.amount_kopecks == 12950
    assert "129,50 ₽" in reply.message
    assert build_charge_reply(period, charges, amount_text="129,501 ₽").status == "clarify_amount"
    assert build_charge_reply(None, charges).status == "clarify_period"


@pytest.mark.parametrize("amount", [-7900, 0, 79.0])
def test_charge_dto_requires_a_positive_integer_debit_magnitude(amount):
    with pytest.raises(ValidationError):
        ChargeOperation(id="synthetic", occurred_on=TODAY, amount_kopecks=amount, description="списание")


def test_charge_description_masks_labelled_credentials_and_phone():
    charge = ChargeOperation(
        id="synthetic", occurred_on=TODAY, amount_kopecks=100,
        description="Подписка, номер +7 (900) 000-00-01, код из СМС: 123456",
    )
    reply = build_charge_reply(ChargePeriod(TODAY, TODAY), [charge])

    assert "123456" not in reply.message and "000-00-01" not in reply.message
