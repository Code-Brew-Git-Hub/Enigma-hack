from .contracts import DiagnosisCard, DiagnosisResult


def build_diagnosis_card(result: DiagnosisResult) -> DiagnosisCard:
    title = "Причина пока не определена"
    next_step_text = None

    if result.reason == 3:
        title = "Абонплата не списалась"
    elif result.reason is not None:
        title = "Диагностика интернета"

    if (
        result.next_step == "top_up_then_toggle_airplane_mode"
        and result.top_up_kopecks is not None
    ):
        rubles, kopecks = divmod(result.top_up_kopecks, 100)
        next_step_text = (
            f"Пополните счёт минимум на {rubles},{kopecks:02d} ₽. "
            "Затем включите и выключите авиарежим."
        )
    elif result.reason is None and result.missing_fact == "billing_status":
        next_step_text = (
            "Статус списания недоступен. "
            "Пока нельзя отличить несписанную абонплату от исчерпанного пакета."
        )

    return DiagnosisCard(
        title=title,
        reason=result.reason,
        top_up_kopecks=result.top_up_kopecks if result.reason is not None else None,
        next_step_text=next_step_text,
    )
