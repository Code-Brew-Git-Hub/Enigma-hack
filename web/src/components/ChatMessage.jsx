import React from 'react';
import { formatBalance } from '../api/chat.js';
import { DemoServiceOffer } from './DemoServiceOffer.jsx';

const bytesPerGigabyte = 1_000_000_000;
const gigabytes = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 9 });

export function ChatMessage({ message, busy, onAction }) {
  const { type, actions } = message;

  return (
    <div className={'message-item' + (type === 'user' ? ' outgoing' : '')}>
      {import.meta.env.MODE === 'demo' && type === 'demo_service_offer'
        ? <DemoServiceOffer offer={message} busy={busy} />
        : <MessageContent message={message} />}
      {actions?.length > 0 && (
        <div className="quick-actions">
          {actions.map((action) => (
            <button type="button" className="quick" key={action.selection?.operation_id ?? (action.kind + ':' + action.label)}
              disabled={busy} onClick={() => onAction(action)}>
              {action.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function MessageContent({ message }) {
  if (message.type === 'balance') {
    const known = Number.isSafeInteger(message.amount);
    return (
      <article className="balance">
        <h2>Баланс</h2>
        <p className={known ? 'amount' : 'missing'}>{formatBalance(message.amount)}</p>
      </article>
    );
  }

  if (message.type === 'package') {
    const { title, remainingBytes } = message;
    const available = Number.isSafeInteger(remainingBytes) && remainingBytes >= 0;
    return (
      <article className="balance">
        <h2>{typeof title === 'string' && title.trim() ? title : 'Остаток интернет-пакета'}</h2>
        <p className={available ? 'amount' : 'missing'}>
          {available ? gigabytes.format(remainingBytes / bytesPerGigabyte) + '\u00a0ГБ' : 'Остаток недоступен'}
        </p>
      </article>
    );
  }

  if (message.type === 'handoff') {
    return (
      <article className="detail-card">
        <h2>{message.title}</h2>
        {message.receipt && (
          <dl className="detail-facts">
            <div>
              <dt>Номер обращения</dt>
              <dd>{message.receipt}</dd>
            </div>
          </dl>
        )}
      </article>
    );
  }

  if (message.type === 'diagnosis' || message.type === 'charge' || message.type === 'account_summary') {
    const rows = Array.isArray(message.details) ? message.details : [];
    const amount = message.minimum_top_up_kopecks;
    return (
      <article className="detail-card">
        <h2>{message.title}</h2>
        {rows.length > 0 && (
          <dl className="detail-facts">
            {rows.map(({ label, value }) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value ?? 'Неизвестно'}</dd>
              </div>
            ))}
          </dl>
        )}
        {'minimum_top_up_kopecks' in message && (
          <div className="next-action">
            <p>Минимум для пополнения</p>
            <strong>{Number.isSafeInteger(amount) && amount > 0 ? formatBalance(amount) : 'Сумма недоступна'}</strong>
          </div>
        )}
        {message.next_step && <p className="next-step">{message.next_step}</p>}
      </article>
    );
  }

  return (
    <p className={'bubble ' + message.type}>
      {message.type === 'user' && <span className="sr-only">Вы: </span>}
      {message.text}
    </p>
  );
}
