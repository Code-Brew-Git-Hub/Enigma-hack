from datetime import date

import pytest

from app.contracts import BillingSnapshot
from app.rules.internet import diagnose_internet


BASE = {
    "allowlist_restriction_active": False,
    "service_codes": [1244],
    "service_list_complete": True,
    "remaining_internet_bytes": 1,
    "balance_kopecks": 0,
}


@pytest.mark.parametrize(
    ("updates", "reason", "step", "amount"),
    [
        ({"allowlist_restriction_active": True, "service_codes": [2207]}, 1, "show_allowed_services", None),
        ({"service_list_complete": False, "service_codes": [2207]}, 2, "open_sim_verification", None),
        ({"service_codes": [2208], "remaining_internet_bytes": 0}, 2, "open_sim_verification", None),
        (
            {"remaining_internet_bytes": 0, "billing_status": 3,
             "subscription_fee_kopecks": 35000, "balance_kopecks": 30000},
            3, "top_up_then_toggle_airplane_mode", 5001,
        ),
        (
            {"remaining_internet_bytes": 0, "billing_status": 3,
             "subscription_fee_kopecks": 35000, "balance_kopecks": -3750},
            3, "top_up_then_toggle_airplane_mode", 38751,
        ),
        (
            {"remaining_internet_bytes": 0, "billing_status": 2, "balance_kopecks": -3750},
            4, "offer_tariff_reset_or_extra_data", None,
        ),
        ({"balance_kopecks": -3750}, 5, "top_up_balance", 4750),
        ({"service_codes": [2027]}, 6, "offer_enable_mobile_internet", None),
        ({"service_codes": [1244, 2027]}, 7, "offer_disable_accessible_internet", None),
        ({}, 8, "check_apn_settings", None),
    ],
)
def test_diagnosis_priority_and_amount(updates, reason, step, amount):
    result = diagnose_internet(BillingSnapshot(**(BASE | updates)))

    assert (result.reason, result.next_step, result.top_up_kopecks) == (reason, step, amount)
    assert result.missing_fact is None


@pytest.mark.parametrize(
    ("updates", "reason", "missing"),
    [
        ({"allowlist_restriction_active": None, "balance_kopecks": -3750}, None, "allowlist_restriction_active"),
        ({"service_list_complete": False}, None, "service_list_complete"),
        ({"remaining_internet_bytes": None}, None, "remaining_internet_bytes"),
        ({"remaining_internet_bytes": 0, "balance_kopecks": -3750}, None, "billing_status"),
        ({"remaining_internet_bytes": 0, "billing_status": 3}, 3, "subscription_fee_kopecks"),
        (
            {"remaining_internet_bytes": 0, "billing_status": 3,
             "subscription_fee_kopecks": 35000, "balance_kopecks": None},
            3, "balance_kopecks",
        ),
        ({"balance_kopecks": None}, None, "balance_kopecks"),
    ],
)
def test_missing_fact_blocks_only_unproven_results(updates, reason, missing):
    result = diagnose_internet(BillingSnapshot(**(BASE | updates)))

    assert result.reason == reason
    assert result.missing_fact == missing
    assert result.top_up_kopecks is None
    assert result.next_step is None
    assert all(fact.field != missing or fact.value is False for fact in result.checked_facts)


def test_nonpositive_top_up_keeps_reason_without_payment_step():
    snapshot = BillingSnapshot(**(BASE | {
        "remaining_internet_bytes": 0,
        "billing_status": 3,
        "subscription_fee_kopecks": 35000,
        "balance_kopecks": 35001,
    }))

    result = diagnose_internet(snapshot)

    assert result.reason == 3
    assert result.top_up_kopecks is None
    assert result.next_step is None


def test_checked_facts_include_only_verified_fields_used_by_diagnosis():
    snapshot = BillingSnapshot(**(BASE | {
        "remaining_internet_bytes": 0,
        "billing_status": 2,
        "next_billing_date": date(2026, 12, 12),
    }))

    result = diagnose_internet(snapshot)

    assert {fact.field: fact.value for fact in result.checked_facts} == {
        "allowlist_restriction_active": False,
        "service_codes": [1244],
        "service_list_complete": True,
        "remaining_internet_bytes": 0,
        "billing_status": 2,
        "next_billing_date": date(2026, 12, 12),
    }
