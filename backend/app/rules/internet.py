from ..contracts import (
    BillingField,
    BillingSnapshot,
    CheckedFact,
    DiagnosisNextStep,
    DiagnosisResult,
)


def diagnose_internet(snapshot: BillingSnapshot) -> DiagnosisResult:
    """Return the first applicable cause in the operator's priority order."""
    facts: list[CheckedFact] = []

    def check(field: BillingField):
        value = getattr(snapshot, field)
        if value is not None:
            facts.append(CheckedFact(field=field, value=value))
        return value

    def result(
        reason: int | None = None,
        step: DiagnosisNextStep | None = None,
        amount: int | None = None,
        missing: BillingField | None = None,
    ) -> DiagnosisResult:
        return DiagnosisResult(
            reason=reason,
            checked_facts=facts,
            top_up_kopecks=amount,
            next_step=step,
            missing_fact=missing,
        )

    restricted = check("allowlist_restriction_active")
    if restricted is None:
        return result(missing="allowlist_restriction_active")
    if restricted:
        return result(1, "show_allowed_services")

    services = check("service_codes")
    if 2207 in services or 2208 in services:
        return result(2, "open_sim_verification")
    if not check("service_list_complete"):
        return result(missing="service_list_complete")

    remaining = check("remaining_internet_bytes")
    if remaining is None:
        return result(missing="remaining_internet_bytes")
    if remaining == 0:
        status = check("billing_status")
        if status is None:
            return result(missing="billing_status")
        if status == 3:
            fee = check("subscription_fee_kopecks")
            if fee is None:
                return result(3, missing="subscription_fee_kopecks")
            balance = check("balance_kopecks")
            if balance is None:
                return result(3, missing="balance_kopecks")
            amount = fee - balance + 1
            if amount <= 0:
                return result(3)
            return result(3, "top_up_then_toggle_airplane_mode", amount)
        check("next_billing_date")
        return result(4, "offer_tariff_reset_or_extra_data")

    balance = check("balance_kopecks")
    if balance is None:
        return result(missing="balance_kopecks")
    if balance < 0:
        return result(5, "top_up_balance", -balance + 1000)
    if 1244 not in services:
        return result(6, "offer_enable_mobile_internet")
    if 2027 in services:
        return result(7, "offer_disable_accessible_internet")
    return result(8, "check_apn_settings")
