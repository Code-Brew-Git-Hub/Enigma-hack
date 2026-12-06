from datetime import date

from .contracts import BillingField, DiagnosisCard, DiagnosisNextStep, DiagnosisResult


_DIAGNOSIS_COPY: dict[int, tuple[str, DiagnosisNextStep, str]] = {
    1: (
        "Действует ограничение по списку доступных сервисов",
        "show_allowed_services",
        "Доступны сервисы из разрешённого списка. Срок снятия ограничения неизвестен.",
    ),
    2: (
        "Действует период охлаждения SIM",
        "open_sim_verification",
        "Чтобы снять ограничение, откройте ссылку для проверки SIM-карты из сообщения оператора.",
    ),
    3: (
        "Абонплата не списалась",
        "top_up_then_toggle_airplane_mode",
        "Пополните счёт минимум на {amount}. Затем включите и выключите авиарежим.",
    ),
    4: (
        "Пакет интернета исчерпан",
        "offer_tariff_reset_or_extra_data",
        "Можно проверить доступность досрочной перезагрузки тарифа или дополнительного пакета.",
    ),
    5: (
        "Баланс отрицательный",
        "top_up_balance",
        "Пополните счёт минимум на {amount}.",
    ),
    6: (
        "Услуга «Мобильный интернет» не подключена",
        "offer_enable_mobile_internet",
        "Можно проверить условия подключения услуги «Мобильный интернет».",
    ),
    7: (
        "Подключён «Доступный интернет»",
        "offer_disable_accessible_internet",
        "При этой услуге работают только Госуслуги и ВКонтакте. Можно проверить условия её отключения.",
    ),
    8: (
        "По данным счёта ограничений нет",
        "check_apn_settings",
        "Проверьте настройки точки доступа (APN). Если это не поможет, можно обратиться к оператору.",
    ),
}

_MISSING_FACT_TEXT: dict[BillingField, str] = {
    "balance_kopecks": "Не удалось получить баланс.",
    "subscription_fee_kopecks": "Размер абонплаты недоступен.",
    "remaining_internet_bytes": "Остаток интернет-пакета недоступен.",
    "billing_status": (
        "Статус списания недоступен. "
        "Пока нельзя отличить несписанную абонплату от исчерпанного пакета."
    ),
    "next_billing_date": "Дата следующего списания недоступна.",
    "allowlist_restriction_active": "Не удалось проверить, действует ли ограничение по списку доступных сервисов.",
    "service_codes": "Не удалось получить сведения о подключённых услугах.",
    "service_list_complete": "Доступен только неполный список услуг. По нему пока нельзя исключить ограничения.",
}


def _format_money(amount_kopecks: int) -> str:
    rubles, kopecks = divmod(abs(amount_kopecks), 100)
    sign = "−" if amount_kopecks < 0 else ""
    return f"{sign}{rubles},{kopecks:02d} ₽"


def build_diagnosis_card(result: DiagnosisResult, *, catalog_checked: bool = False,
                         has_offers: bool = False) -> DiagnosisCard:
    reason = result.reason
    missing_fact_text = _MISSING_FACT_TEXT.get(result.missing_fact) if result.missing_fact else None
    if reason is None:
        return DiagnosisCard(
            title="Причина пока не определена",
            reason=None,
            top_up_kopecks=None,
            next_step_text=missing_fact_text or "Для диагноза пока недостаточно данных.",
        )

    title, expected_step, instruction = _DIAGNOSIS_COPY[reason]
    checked_facts = {fact.field: fact.value for fact in result.checked_facts}
    top_up_kopecks = None
    if reason in (3, 5):
        if (
            result.next_step == expected_step
            and result.top_up_kopecks is not None
            and missing_fact_text is None
        ):
            top_up_kopecks = result.top_up_kopecks
            instruction = instruction.format(amount=_format_money(top_up_kopecks))
            balance = checked_facts.get("balance_kopecks")
            if reason == 5 and type(balance) is int and balance < 0:
                instruction = f"Баланс {_format_money(balance)}. {instruction}"
        else:
            instruction = "Минимальную сумму пополнения пока рассчитать не удалось."
            if missing_fact_text:
                instruction = f"{missing_fact_text} {instruction}"
    elif result.next_step != expected_step:
        instruction = missing_fact_text or "Следующий шаг пока не удалось определить."
    elif reason == 4:
        next_billing_date = checked_facts.get("next_billing_date")
        speed_note = "Скорость снижена до следующего списания."
        if isinstance(next_billing_date, date):
            speed_note = f"Скорость снижена до следующего списания {next_billing_date:%d.%m.%Y}."
        instruction = f"{speed_note} {instruction}"

    if catalog_checked and reason in (4, 6, 7) and result.next_step == expected_step:
        availability = ("Доступные предложения показаны ниже." if has_offers
                        else "В каталоге нет подтверждённых предложений для вашего номера.")
        if reason == 4:
            instruction = f"{speed_note} {availability}"
        elif reason == 7:
            instruction = f"При этой услуге работают только Госуслуги и ВКонтакте. {availability}"
        else:
            instruction = availability

    return DiagnosisCard(
        title=title,
        reason=reason,
        top_up_kopecks=top_up_kopecks,
        next_step_text=instruction,
        next_step_url="https://whitelist.motivtelecom.ru/" if result.next_step == "show_allowed_services" else None,
    )
