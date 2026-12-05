import { randomUUID } from 'node:crypto';

const choices = [
  { id: 'demo-charge-1', occurred_on: '2026-12-04', amount_kopecks: 7900, description: 'Подписка «Музыка»' },
  { id: 'demo-charge-2', occurred_on: '2026-12-04', amount_kopecks: 7900, description: 'Пакет минут' },
];

function offerChoices(session, expired = false) {
  const choiceSetId = 'demo-set-' + randomUUID();
  session.chargeChoiceSetId = expired ? null : choiceSetId;
  return {
    decision: 'clarify',
    message: 'Нашёл несколько списаний. Какое объяснить?',
    charge: { status: 'choose_operation', choice_set_id: choiceSetId, choices },
  };
}

export function demoChargeEvent(question, selection, session) {
  const pendingPeriod = session.pendingChargePeriod;
  const activeChoiceSet = session.chargeChoiceSetId;
  session.pendingChargePeriod = false;
  session.chargeChoiceSetId = null;

  if (selection) {
    const operation = activeChoiceSet === selection.choice_set_id
      && choices.find(({ id }) => id === selection.operation_id);
    if (!operation) {
      return {
        decision: 'clarify',
        message: 'Этот список списаний уже устарел. Запросите списания за нужный период ещё раз.',
        charge: { status: 'invalid_selection' },
      };
    }
    return {
      decision: 'self',
      message: '04.12.2026 списано 79 ₽. Назначение операции — ' + operation.description + '.',
      charge: { status: 'matched' },
    };
  }

  if (question === 'проверь списания' || question === 'за что списали') {
    session.pendingChargePeriod = true;
    return {
      decision: 'clarify',
      message: 'За какую дату или период проверить списания?',
      charge: { status: 'clarify_period' },
    };
  }
  if (pendingPeriod && question === 'вчера') return offerChoices(session);
  if (pendingPeriod && question === 'сегодня') {
    return {
      decision: 'self',
      message: 'В детализации за этот период списаний нет.',
      charge: { status: 'empty_period' },
    };
  }
  if (question === 'покажи устаревший выбор списания') return offerChoices(session, true);
  if (question === 'ошибка чтения детализации') {
    return {
      type: 'error',
      code: 'charge_read_failed',
      message: 'Не удалось получить детализацию. Попробуйте позже.',
    };
  }
  return null;
}
