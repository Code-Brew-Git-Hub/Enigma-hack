from datetime import date

import pytest

from app.contracts import CheckedFact, DiagnosisResult
from app.diagnosis_card import build_diagnosis_card


@pytest.mark.parametrize(
    ("reason", "next_step", "amount", "title", "step_fragments"),
    [
        (
            1, "show_allowed_services", None, "Действует ограничение по списку доступных сервисов",
            ("разрешённого списка", "Срок снятия ограничения неизвестен"),
        ),
        (2, "open_sim_verification", None, "Действует период охлаждения SIM", ("проверки SIM-карты", "сообщения оператора")),
        (3, "top_up_then_toggle_airplane_mode", 5001, "Абонплата не списалась", ("50,01 ₽", "авиарежим")),
        (
            4, "offer_tariff_reset_or_extra_data", None, "Пакет интернета исчерпан",
            ("Скорость снижена до следующего списания", "перезагрузки тарифа", "дополнительного пакета"),
        ),
        (5, "top_up_balance", 4750, "Баланс отрицательный", ("47,50 ₽",)),
        (
            6, "offer_enable_mobile_internet", None, "Услуга «Мобильный интернет» не подключена",
            ("условия подключения",),
        ),
        (
            7, "offer_disable_accessible_internet", None, "Подключён «Доступный интернет»",
            ("только Госуслуги и ВКонтакте", "условия её отключения"),
        ),
        (8, "check_apn_settings", None, "По данным счёта ограничений нет", ("APN", "оператору")),
    ],
)
def test_diagnosis_card_covers_each_reason(reason, next_step, amount, title, step_fragments):
    card = build_diagnosis_card(
        DiagnosisResult(
            reason=reason,
            checked_facts=[],
            top_up_kopecks=amount,
            next_step=next_step,
            missing_fact=None,
        )
    )

    assert card.reason == reason
    assert card.title == title
    assert card.top_up_kopecks == amount
    assert card.next_step_text is not None
    assert all(fragment in card.next_step_text for fragment in step_fragments)
    if reason == 1:
        assert card.next_step_url == "https://whitelist.motivtelecom.ru/"
    else:
        assert card.next_step_url is None


def test_missing_status_hides_the_diagnosis_and_amount():
    card = build_diagnosis_card(
        DiagnosisResult(
            reason=None,
            checked_facts=[CheckedFact(field="remaining_internet_bytes", value=0)],
            top_up_kopecks=None,
            next_step=None,
            missing_fact="billing_status",
        )
    )

    assert card.title == "Причина пока не определена"
    assert card.reason is None
    assert card.top_up_kopecks is None
    assert card.next_step_text is not None
    assert "Статус списания недоступен" in card.next_step_text
    assert "₽" not in card.next_step_text


def test_known_reason_is_kept_when_the_fee_is_missing():
    card = build_diagnosis_card(
        DiagnosisResult(
            reason=3,
            checked_facts=[CheckedFact(field="billing_status", value=3)],
            top_up_kopecks=None,
            next_step=None,
            missing_fact="subscription_fee_kopecks",
        )
    )

    assert card.title == "Абонплата не списалась"
    assert card.reason == 3
    assert card.top_up_kopecks is None
    assert card.next_step_text == (
        "Размер абонплаты недоступен. Минимальную сумму пополнения пока рассчитать не удалось."
    )


def test_package_card_shows_only_a_verified_billing_date():
    card = build_diagnosis_card(
        DiagnosisResult(
            reason=4,
            checked_facts=[CheckedFact(field="next_billing_date", value=date(2026, 12, 12))],
            top_up_kopecks=None,
            next_step="offer_tariff_reset_or_extra_data",
            missing_fact=None,
        )
    )

    assert card.next_step_text is not None
    assert "12.12.2026" in card.next_step_text


def test_negative_balance_card_formats_the_balance_and_rule_amount_separately():
    card = build_diagnosis_card(
        DiagnosisResult(
            reason=5,
            checked_facts=[CheckedFact(field="balance_kopecks", value=-3750)],
            top_up_kopecks=4750,
            next_step="top_up_balance",
            missing_fact=None,
        )
    )

    assert card.next_step_text == "Баланс −37,50 ₽. Пополните счёт минимум на 47,50 ₽."


def test_inconsistent_top_up_step_does_not_expose_a_payment_amount():
    card = build_diagnosis_card(
        DiagnosisResult(
            reason=3,
            checked_facts=[],
            top_up_kopecks=5001,
            next_step="top_up_balance",
            missing_fact=None,
        )
    )

    assert card.top_up_kopecks is None
    assert card.next_step_text == "Минимальную сумму пополнения пока рассчитать не удалось."
