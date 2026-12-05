import React, { useEffect, useId, useRef, useState } from 'react';
import { formatBalance } from '../api/chat.js';

const demoCode = '123456';
const expiredCode = '000000';

const resultMessage = {
  activate: 'Услуга подключена в учебном режиме.',
  deactivate: 'Услуга отключена в учебном режиме.',
  cancelled: 'Действие отменено.',
  expired: 'Срок действия кода истёк. Запросите условия ещё раз.',
  rejected: 'Запрос отклонён. Изменение в учебном сценарии не выполнено.',
  unknown: 'Результат не подтверждён. Сначала проверьте состояние услуги.',
};

export function DemoServiceOffer({ offer, busy }) {
  const { action, outcome } = offer;
  const [phase, setPhase] = useState('offer');
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const fieldId = useId();
  const field = useRef(null);
  const title = action === 'activate' ? 'Подключить услугу' : 'Отключить услугу';
  const result = resultMessage[phase];

  useEffect(() => {
    if (phase === 'code') field.current?.focus();
    if (phase !== 'checking') return;
    const pending = setTimeout(() => setPhase(outcome === 'accepted' ? action : outcome), 350);
    return () => clearTimeout(pending);
  }, [phase, action, outcome]);

  function cancel() {
    setCode('');
    setPhase('cancelled');
  }

  function confirm(event) {
    event.preventDefault();
    if (phase !== 'code' || busy) return;
    if (code === expiredCode) {
      setPhase('expired');
    } else if (code !== demoCode) {
      setError('Код неверный. Проверьте код и попробуйте ещё раз.');
      field.current?.focus();
    } else {
      setPhase('checking');
    }
    setCode('');
  }

  return (
    <article className="detail-card service-offer">
      <h2>{title} «{offer.name}»</h2>
      <dl className="detail-facts">
        <div>
          <dt>Стоимость</dt>
          <dd>{formatBalance(offer.priceKopecks)} в месяц</dd>
        </div>
      </dl>
      <p className="next-step">{offer.terms}</p>
      {phase === 'offer' && (
        <div className="quick-actions">
          <button type="button" className="quick" disabled={busy} onClick={() => setPhase('code')}>
            {title}
          </button>
          <button type="button" className="quick" disabled={busy} onClick={cancel}>Отмена</button>
        </div>
      )}
      {phase === 'code' && (
        <form className="service-code" onSubmit={confirm}>
          <label htmlFor={fieldId}>Код подтверждения</label>
          <p id={fieldId + '-hint'}>SMS не отправляется. Учебный код — {demoCode}.</p>
          <input id={fieldId} ref={field} inputMode="numeric" autoComplete="off" maxLength={6}
            value={code} disabled={busy} aria-invalid={Boolean(error)}
            aria-describedby={fieldId + '-hint' + (error ? ' ' + fieldId + '-error' : '')}
            onChange={(event) => {
              setCode(event.target.value.replace(/\D/gu, '').slice(0, 6));
              setError('');
            }} />
          {error && <p id={fieldId + '-error'} className="bubble error" role="alert">{error}</p>}
          <div className="quick-actions">
            <button type="submit" className="quick" disabled={busy || code.length !== 6}>Подтвердить код</button>
            <button type="button" className="quick" disabled={busy} onClick={cancel}>Отмена</button>
          </div>
        </form>
      )}
      {phase === 'checking' && <p className="next-step" role="status">Проверяем учебный код…</p>}
      {result && <p className="next-step" role="status">{result}</p>}
    </article>
  );
}
