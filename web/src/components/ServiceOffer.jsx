import React, { useEffect, useRef, useState } from 'react';
import { formatBalance } from '../api/chat.js';
import { operationRequest } from '../api/operations.js';

const labels = {
  offered: 'Проверьте цену и условия перед подтверждением.',
  code_required: 'Введите код из SMS. Он не попадёт в историю чата.',
  invalid_code: 'Неверный код. Проверьте SMS и попробуйте ещё раз.',
  succeeded: 'Стенд подтвердил изменение услуги.',
  cancelled: 'Операция отменена.', expired: 'Срок предложения истёк. Запросите условия заново.',
  terms_changed: 'Условия изменились. Запросите новое предложение.',
  rejected: 'Стенд отклонил запрос. Проверьте доступность услуги.',
  sms_unknown: 'Отправка SMS не подтверждена. Повторная отправка заблокирована.',
  confirmation_unknown: 'Результат изменения неизвестен. Повтор заблокирован; обратитесь к оператору.',
};

export function ServiceOffer({ offer, token, conversation, disabled }) {
  const [state, setState] = useState('offered');
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const active = useRef(null);
  useEffect(() => () => active.current?.abort(), []);
  async function step(action) {
    if (active.current || disabled) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true); setError('');
    const input = action === 'code' ? { code } : {};
    setCode('');
    try {
      const result = await operationRequest(`/api/offers/${encodeURIComponent(offer.offer_id)}/${action}`, token, conversation, input, controller.signal);
      if (!controller.signal.aborted) setState(result.status);
    } catch (problem) {
      if (controller.signal.aborted) return;
      // Reconcile the registered intent; never replay a POST after a lost reply.
      setState(action === 'confirm' ? 'sms_unknown' : action === 'code' ? 'confirmation_unknown' : state);
      setError(problem.message);
      try {
        const result = await operationRequest(`/api/offers/${encodeURIComponent(offer.offer_id)}`, token, conversation, undefined, controller.signal);
        if (!controller.signal.aborted) setState(result.status);
      } catch { /* The uncertain state remains visible. */ }
    } finally {
      active.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return <article className="detail-card service-offer">
    <h2>{offer.action === 'activate' ? 'Подключить' : 'Отключить'}: {offer.name}</h2>
    <p>Стоимость услуги: {formatBalance(offer.price_kopecks)} · {offer.period}</p>
    <p>{offer.conditions}</p>
    <p role="status">{busy ? 'Проверяем результат…' : labels[state] || 'Результат не подтверждён.'}</p>
    {error && <p role="alert">{error}</p>}
    {state === 'offered' && <button className="quick" disabled={disabled || busy} onClick={() => step('confirm')}>Подтвердить и получить SMS</button>}
    {['code_required', 'invalid_code'].includes(state) && <form className="service-code" onSubmit={(event) => { event.preventDefault(); void step('code'); }}>
      <label>Код из SMS<input type="password" inputMode="numeric" autoComplete="one-time-code" value={code} maxLength={8}
        onChange={(event) => setCode(event.target.value.replace(/\D/gu, ''))} disabled={disabled || busy} /></label>
      <button className="quick" disabled={disabled || busy || !/^\d{4,8}$/u.test(code)}>Применить изменение</button>
    </form>}
    {['offered', 'code_required', 'invalid_code'].includes(state) && <button className="quick" disabled={disabled || busy} onClick={() => step('cancel')}>Отмена</button>}
  </article>;
}
