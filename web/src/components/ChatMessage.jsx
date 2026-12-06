import React from 'react';
import { formatBalance, formatPackage } from '../api/chat.js';
import { DemoServiceOffer } from './DemoServiceOffer.jsx';
import { ServiceOffer } from './ServiceOffer.jsx';
import { formatGigabytes, formatBillingDate } from '../api/operations.js';

export function ChatMessage({ message, busy, onAction, token, conversation }) {
  const { type, actions } = message;

  return (
    <div className={'message-item' + (type === 'user' ? ' outgoing' : '')}>
      {type === 'service_offer' ? <ServiceOffer offer={message} token={token} conversation={conversation} disabled={busy} />
        : import.meta.env.MODE === 'demo' && type === 'demo_service_offer'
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
  if (message.type === 'tariff' || message.type === 'billing_date') {
    return <article className="balance"><h2>{message.title}</h2>
      {message.type === 'tariff' ? <><p>{message.name || 'Название недоступно'}</p><p>{message.subscription_fee_kopecks == null ? 'Абонплата недоступна' : formatBalance(message.subscription_fee_kopecks)}</p></>
        : <p>{formatBillingDate(message.next_billing_date)}</p>}
    </article>;
  }
  if (message.type === 'handoff_offer') {
    return <article className="detail-card"><h2>{message.title}</h2><p>{message.summary}</p>
      {message.checked?.map((fact, index) => <p key={index}>{fact}</p>)}
    </article>;
  }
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
          {Object.hasOwn(message, 'remainingGigabytes') ? formatGigabytes(message.remainingGigabytes) : formatPackage(remainingBytes)}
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
        {message.next_step_url && (
          <div className="quick-actions">
            <a className="quick" href={message.next_step_url} target="_blank" rel="noopener noreferrer">
              Открыть список разрешённых сервисов
            </a>
          </div>
        )}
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
