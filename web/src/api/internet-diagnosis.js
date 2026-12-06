import { formatBalance } from './chat.js';

const postPaymentAdvice = 'После пополнения включите и выключите авиарежим.';

export function diagnosisCardMessage(card, preview) {
  const hasAmount = Number.isSafeInteger(card.reason) && card.currency === 'RUB'
    && Number.isSafeInteger(card.top_up_kopecks) && card.top_up_kopecks > 0;
  const message = {
    type: 'diagnosis',
    title: card.title,
    next_step: hasAmount && card.reason === 3 ? postPaymentAdvice : card.next_step_text,
  };

  if (hasAmount) message.minimum_top_up_kopecks = card.top_up_kopecks;
  if (card.reason === 1 && card.next_step_url === 'https://whitelist.motivtelecom.ru/') {
    message.next_step_url = card.next_step_url;
  }
  if (preview && hasAmount && card.reason === 3) {
    message.actions = [{ kind: 'demo_top_up', label: 'Пополнить счёт' }];
  }
  return message;
}

export function internetDiagnosisMessage(diagnosis, demoMode = false) {
  if (!diagnosis) return null;

  if (diagnosis.reason === null) {
    return {
      type: 'assistant',
      text: diagnosis.missing_fact === 'billing_status'
        ? 'Не удалось определить причину. Не удалось проверить статус списания абонплаты.'
        : 'Не удалось определить причину. Не хватает данных для диагностики.',
    };
  }
  if (diagnosis.reason !== 3) return null;

  const details = [];
  for (const fact of Array.isArray(diagnosis.checked_facts) ? diagnosis.checked_facts : []) {
    if (fact?.field === 'remaining_internet_bytes' && fact.value === 0) {
      details.push({ label: 'Остаток интернета', value: '0 ГБ' });
    } else if (fact?.field === 'subscription_fee_kopecks' && Number.isSafeInteger(fact.value)) {
      details.push({ label: 'Абонплата', value: formatBalance(fact.value) });
    } else if (fact?.field === 'balance_kopecks' && Number.isSafeInteger(fact.value)) {
      details.push({ label: 'Баланс', value: formatBalance(fact.value) });
    }
  }

  const card = { type: 'diagnosis', title: 'Абонплата не списалась', details };
  const topUpStep = diagnosis.next_step === 'top_up_then_toggle_airplane_mode';
  const hasAmount = Number.isSafeInteger(diagnosis.top_up_kopecks) && diagnosis.top_up_kopecks > 0;
  if (hasAmount) card.minimum_top_up_kopecks = diagnosis.top_up_kopecks;
  if (topUpStep) card.next_step = postPaymentAdvice;
  if (demoMode && topUpStep && hasAmount) {
    card.actions = [{ kind: 'demo_top_up', label: 'Пополнить счёт' }];
  }
  return card;
}
