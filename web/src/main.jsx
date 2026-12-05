import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ChatError, formatBalance, requestChat } from './api/chat.js';
import { diagnosisCardMessage, internetDiagnosisMessage } from './api/internet-diagnosis.js';
import { ChatMessage } from './components/ChatMessage.jsx';
import { consumeWebViewToken } from './api/webview-session.js';
import './style.css';
import { newConversationId, operationRequest } from './api/operations.js';

const demoMode = import.meta.env.MODE === 'demo';
const standMode = import.meta.env.MODE === 'stand';
const greeting = standMode
  ? 'Здравствуйте! Проверю баланс и помогу узнать, почему не работает интернет.'
  : 'Здравствуйте! Могу проверить баланс, интернет или помочь со списаниями.';

const handoffLabels = {
  accepted: 'Обращение передано оператору',
  rejected: 'Не удалось передать обращение',
  unknown: 'Передача обращения не подтверждена',
};

function handoffMessage(event) {
  const { handoff, message } = event;
  if (event.decision !== 'handoff' || !Object.hasOwn(handoffLabels, handoff?.status)) {
    return null;
  }

  return {
    type: 'handoff',
    title: typeof message === 'string' && message.trim() ? message : handoffLabels[handoff.status],
    receipt: handoff.status === 'accepted' && typeof handoff.id === 'string' ? handoff.id.trim() : '',
  };
}

function visibleActions(actions) {
  if (!Array.isArray(actions)) return [];

  return actions.filter((action) => {
    if (typeof action?.label !== 'string' || !action.label.trim()) return false;
    if (action.kind === 'reply') return typeof action.text === 'string' && Boolean(action.text.trim());
    return demoMode && (action.kind === 'handoff' || action.kind === 'offer_details');
  });
}

function chargeActions(charge) {
  if (charge?.status !== 'choose_operation'
    || typeof charge.choice_set_id !== 'string' || !charge.choice_set_id.trim()
    || !Array.isArray(charge.choices)) return [];

  return charge.choices.filter((choice) =>
    typeof choice?.id === 'string' && choice.id.trim()
    && typeof choice.occurred_on === 'string' && /^\d{4}-\d{2}-\d{2}$/u.test(choice.occurred_on)
    && Number.isSafeInteger(choice.amount_kopecks) && choice.amount_kopecks > 0
    && typeof choice.description === 'string' && choice.description.trim()
  ).map((choice) => ({
    kind: 'charge_selection',
    label: [
      choice.occurred_on.split('-').reverse().join('.'),
      formatBalance(choice.amount_kopecks),
      choice.description,
    ].join(' · '),
    selection: { choice_set_id: charge.choice_set_id, operation_id: choice.id },
  }));
}

function Chat({ sessionToken, ready, liveStand }) {
  const [conversation] = useState(newConversationId);
  const [text, setText] = useState('');
  const [messages, setMessages] = useState([]);
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [retryText, setRetryText] = useState('');
  const active = useRef(null);
  const nextId = useRef(0);
  const end = useRef(null);
  const statusElement = useRef(null);

  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest' });
  }, [messages, status]);

  function append(...items) {
    const entries = items.map((item) => ({ ...item, id: nextId.current++ }));
    setMessages((previous) => [...previous, ...entries]);
  }

  function runAction(action) {
    if (action.kind === 'confirm_handoff') void confirmHandoff(action.offer_id);
    if (action.kind === 'reply') void send(action.text);
    if (action.kind === 'charge_selection') void send(action.label, action.selection);
    if (demoMode && action.kind === 'handoff') void send('Передать оператору');
    if (demoMode && action.kind === 'offer_details') void send('Посмотреть условия отключения');
    if (action.kind === 'demo_top_up') {
      append({ type: 'assistant', text: 'Учебный режим. Ссылка на пополнение не создаётся.' });
    }
  }

  async function confirmHandoff(offerId) {
    if (!ready || active.current || sessionExpired) return;
    const controller = new AbortController(); active.current = controller; setBusy(true);
    setStatus('Передаём обращение оператору…');
    setMessages((items) => items.map((item) => ({ ...item, actions: item.actions?.filter((a) => a.offer_id !== offerId) })));
    try {
      const result = await operationRequest(`/api/handoffs/${encodeURIComponent(offerId)}/confirm`, sessionToken, conversation, {}, controller.signal);
      if (!controller.signal.aborted) append({ type: 'handoff', title: handoffLabels[result.handoff?.status] || handoffLabels.unknown,
        receipt: result.handoff?.status === 'accepted' ? result.handoff.id : '' });
    } catch (error) {
      if (!controller.signal.aborted) append({ type: 'error', text: error.code === 'invalid_session' ? error.message : handoffLabels.unknown });
    } finally {
      active.current = null;
      if (!controller.signal.aborted) { setBusy(false); setStatus(''); }
    }
  }

  async function loadServices() {
    if (!ready || active.current || sessionExpired) return;
    const controller = new AbortController(); active.current = controller; setBusy(true); setStatus('Проверяю доступные услуги…');
    try {
      const result = await operationRequest('/api/services', sessionToken, conversation, undefined, controller.signal);
      if (controller.signal.aborted) return;
      append({ type: 'assistant', text: result.services.length ? 'Выберите услугу, затем проверьте условия.' : 'Нет доступных услуг с подтверждёнными условиями.' });
      for (const service of result.services) {
        const card = await operationRequest('/api/offers', sessionToken, conversation, { service_id: service.service_id, action: service.action }, controller.signal);
        if (controller.signal.aborted) return;
        append(card);
      }
    } catch (error) { if (!controller.signal.aborted) append({ type: 'error', text: error.message }); }
    finally { active.current = null; if (!controller.signal.aborted) { setBusy(false); setStatus(''); } }
  }

  async function send(rawText, chargeSelection) {
    const question = rawText.trim();
    if (!ready || !question || active.current || sessionExpired) return;

    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setRetryText('');
    setText('');
    setStatus('Отправляем запрос…');
    const obsoleteAction = ({ kind }) => kind === 'charge_selection'
      || (kind === 'handoff' && question === 'Передать оператору');
    setMessages((previous) => previous.map((item) =>
      item.actions?.some(obsoleteAction)
        ? { ...item, actions: item.actions.filter((action) => !obsoleteAction(action)) }
        : item
    ));
    append({ type: 'user', text: question });

    const timingStart = performance.now();
    let statusPaintMs = null;
    let firstEventMs = null;
    let measuredTurn = null;
    let secondFrame;
    const firstFrame = import.meta.env.DEV ? requestAnimationFrame(() => {
      secondFrame = requestAnimationFrame(() => {
        if (statusElement.current?.textContent && statusElement.current.getClientRects().length) {
          statusPaintMs = performance.now() - timingStart;
        }
      });
    }) : null;

    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 30000);

    try {
      const payload = { ...(chargeSelection ? { charge_selection: chargeSelection } : { text: question }), conversation_id: conversation };
      for await (const event of requestChat(payload, controller.signal, sessionToken)) {
        if (controller.signal.aborted) return;
        firstEventMs ??= performance.now() - timingStart;
        measuredTurn ??= event.turn_id;
        if (event.type === 'accepted') setStatus('Запрос принят.');
        if (event.type === 'progress' && typeof event.message === 'string') {
          setStatus(event.message);
        }
        if (event.type === 'error') {
          throw new ChatError(event.code, event.message || 'Не удалось получить ответ. Попробуйте ещё раз.');
        }
        if (event.type === 'result') {
          const cards = Array.isArray(event.cards) ? event.cards : [];
          const hasDiagnosisCard = cards.some((card) => card?.type === 'diagnosis');
          const diagnosis = hasDiagnosisCard ? null : internetDiagnosisMessage(event.diagnosis, demoMode);
          const items = diagnosis ? [diagnosis] : [];
          const handoff = handoffMessage(event);
          if (handoff) items.push(handoff);
          const actions = [...visibleActions(event.actions), ...chargeActions(event.charge)];
          const routeOnly = demoMode && event.decision === 'handoff' && !handoff && !cards.length
            && !actions.some(({ kind }) => kind === 'handoff');
          const message = routeOnly ? handoffLabels.unknown : event.message;
          if (!diagnosis && !handoff && typeof message === 'string' && message.trim()) {
            items.push({ type: 'assistant', text: message, actions });
          }

          for (const card of cards) {
            if (card?.type === 'balance') {
              const amount = card.currency === 'RUB' ? card.amount_kopecks : null;
              items.push({ type: 'balance', amount });
            } else if (card?.type === 'diagnosis') {
              items.push(diagnosisCardMessage(card, demoMode && event.mode === 'diagnosis_preview'));
            } else if (card?.type === 'package') {
              items.push({
                type: 'package',
                title: card.title,
                remainingBytes: card.remaining_internet_bytes,
                ...(Object.hasOwn(card, 'remaining_gigabytes') ? { remainingGigabytes: card.remaining_gigabytes } : {}),
              });
            } else if (['tariff', 'billing_date', 'service_offer'].includes(card?.type)) {
              items.push(card);
            } else if (card?.type === 'handoff_offer') {
              items.push({ ...card, actions: [{ kind: 'confirm_handoff', label: 'Передать оператору', offer_id: card.offer_id }] });
            } else if (demoMode && card?.type === 'demo_service_offer') {
              items.push(card);
            } else if (demoMode && card?.type === 'demo_account_summary') {
              items.push({ type: 'account_summary', title: card.title, details: card.details });
            } else if (demoMode && card?.type === 'charge') {
              items.push({ ...card, actions: visibleActions(card.actions) });
            }
          }

          if (!items.length) throw new ChatError('empty_result', 'Не удалось отобразить ответ.');
          append(...items);
        }
      }
    } catch (error) {
      if (controller.signal.aborted && !timedOut) return;
      if (error.code === 'invalid_session') {
        setSessionExpired(true);
        setText('');
        setMessages([{ id: nextId.current++, type: 'error', text: error.message }]);
      } else {
        const message = timedOut
          ? 'Ответ задерживается. Попробуйте отправить запрос ещё раз.'
          : error instanceof ChatError
            ? error.message
            : 'Не удалось связаться с чатом. Проверьте соединение и попробуйте ещё раз.';
        append({ type: 'error', text: message });
        if (!chargeSelection) setRetryText(question);
      }
    } finally {
      if (firstFrame !== null) cancelAnimationFrame(firstFrame);
      if (secondFrame !== undefined) cancelAnimationFrame(secondFrame);
      if (import.meta.env.DEV) console.info('[chat-timing]', JSON.stringify({
        status_paint_ms: statusPaintMs, first_event_ms: firstEventMs,
        complete_ms: performance.now() - timingStart, turn_id: measuredTurn,
        aborted: controller.signal.aborted,
      }));
      clearTimeout(timeout);
      active.current = null;
      if (!controller.signal.aborted || timedOut) {
        setStatus('');
        setBusy(false);
      }
    }
  }

  return (
    <>
      <section className="conversation" aria-label="История сообщений">
        <div className="welcome">
          <p className="bubble assistant">{greeting}</p>
          {ready && !messages.length && !busy && !sessionExpired && (
            <div className="quick-actions">
              <button type="button" className="quick" onClick={() => send('Сколько денег осталось?')}>
                Проверить баланс
              </button>
              <button type="button" className="quick" onClick={() => send('Не работает интернет')}>
                Не работает интернет
              </button>
            </div>
          )}
        </div>

        {ready && !sessionExpired && <div className="quick-actions">
          <button className="quick" disabled={busy} onClick={() => send('Мой тариф')}>Тариф</button>
          <button className="quick" disabled={busy} onClick={() => send('Дата списания')}>Дата списания</button>
          <button className="quick" disabled={busy} onClick={() => send('Остаток пакета')}>Остаток пакета</button>
          {liveStand && <button className="quick" disabled={busy} onClick={loadServices}>Услуги</button>}
        </div>}
        <div className="transcript" role="log" aria-label="Сообщения чата">
          {messages.map((message) => (
            <ChatMessage key={message.id} message={message} busy={busy || sessionExpired} onAction={runAction} token={sessionToken} conversation={conversation} />
          ))}
        </div>

        <div ref={statusElement} className={status ? 'progress' : 'sr-only'} role="status" aria-atomic="true">
          {status && <span className="progress-dot" aria-hidden="true" />}
          {status}
        </div>
        {retryText && (
          <button type="button" className="quick" onClick={() => send(retryText)}>
            Повторить запрос
          </button>
        )}
        <div ref={end} aria-hidden="true" />
      </section>

      <form className="composer" onSubmit={(event) => {
        event.preventDefault();
        void send(text);
      }}>
        <label className="sr-only" htmlFor="question">Сообщение</label>
        <input id="question" value={text} onChange={(event) => setText(event.target.value)}
          disabled={!ready || sessionExpired} placeholder="Напишите вопрос" autoComplete="off" enterKeyHint="send" />
        <button type="submit" className="send" disabled={!ready || busy || sessionExpired || !text.trim()}>
          Отправить
        </button>
      </form>
    </>
  );
}

function App() {
  const [webviewToken, setWebviewToken] = useState(() => demoMode || standMode ? null : consumeWebViewToken(window.location, window.history));
  const [entryRevision, setEntryRevision] = useState(0);
  const [runtime, setRuntime] = useState(null);
  const loginEnabled = standMode || runtime?.stand_login === true;
  const [sessionId, setSessionId] = useState(demoMode ? 'A' : '1');
  const [standToken, setStandToken] = useState(null);
  const [standStatus, setStandStatus] = useState('Входим на учебный стенд…');
  const [loginAttempt, setLoginAttempt] = useState(0);
  const [sessions, setSessions] = useState(null);
  const [sessionStatus, setSessionStatus] = useState('Загружаем учебные сессии…');

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/config', { signal: controller.signal, cache: 'no-store' }).then((response) => response.ok ? response.json() : null)
      .then((value) => { if (!controller.signal.aborted) setRuntime(value); }).catch(() => {});
    function receiveToken() {
      const token = consumeWebViewToken(window.location, window.history);
      if (token) { setWebviewToken(token); setEntryRevision((value) => value + 1); }
    }
    window.addEventListener('hashchange', receiveToken);
    return () => { controller.abort(); window.removeEventListener('hashchange', receiveToken); };
  }, []);

  useEffect(() => {
    if (!loginEnabled || webviewToken) return;
    const controller = new AbortController();
    setStandStatus('Входим на учебный стенд…');
    setStandToken(null);
    async function login() {
      try {
        const response = await fetch(standMode ? '/api/local/session' : '/api/session', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ fixture: Number(sessionId) }), signal: controller.signal,
        });
        const result = await response.json();
        if (!response.ok || typeof result.token !== 'string') throw new Error('Login failed');
        if (controller.signal.aborted) return;
        setStandToken(result.token);
        setStandStatus('');
      } catch {
        if (!controller.signal.aborted) setStandStatus('Не удалось войти. Повторите вход.');
      }
    }
    void login();
    return () => controller.abort();
  }, [sessionId, loginAttempt, loginEnabled, webviewToken]);

  useEffect(() => {
    if (!demoMode) return;
    const controller = new AbortController();

    async function loadSessions() {
      try {
        const response = await fetch('/api/demo/sessions', {
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('Demo sessions unavailable');
        const available = await response.json();
        if (controller.signal.aborted) return;
        setSessions(available);
        setSessionStatus('');
      } catch {
        if (!controller.signal.aborted) {
          setSessionStatus('Не удалось загрузить учебные сессии. Обновите страницу.');
        }
      }
    }

    void loadSessions();
    return () => controller.abort();
  }, []);

  const sessionToken = webviewToken || (loginEnabled ? standToken : demoMode
    ? sessions?.find((session) => session.id === sessionId)?.token : null);

  return (
    <main className={demoMode || (loginEnabled && !webviewToken) ? 'chat chat--demo' : 'chat'} aria-labelledby="chat-title">
      <header className="chat-header">
        <span className="brand-mark" aria-hidden="true">М</span>
        <div>
          <h1 id="chat-title">Поддержка Мотива</h1>
          {demoMode && <p className="mode">Учебные данные</p>}
          {(standMode || runtime?.mode === 'stand') && <p className="mode">Учебный стенд Мотива</p>}
          {!demoMode && !loginEnabled && !webviewToken && <p className="mode">Откройте чат из приложения с действующей сессией.</p>}
          {runtime?.mode === 'simulator' && !demoMode && <p className="mode">Локальный имитатор</p>}
        </div>
      </header>

      {demoMode && (
        <div className="demo-session">
          <label htmlFor="demo-session">Тестовая сессия</label>
          <select id="demo-session" value={sessionId} disabled={!sessions}
            onChange={(event) => setSessionId(event.target.value)}>
            <option value="A">Абонент A</option>
            <option value="B">Абонент B</option>
            <option value="">Без токена</option>
          </select>
          {sessionStatus && <p className="session-status" role="status">{sessionStatus}</p>}
        </div>
      )}

      {loginEnabled && !webviewToken && (
        <div className="demo-session">
          <label htmlFor="stand-session">Учебный абонент</label>
          <select id="stand-session" value={sessionId} onChange={(event) => {
            setStandToken(null);
            setSessionId(event.target.value);
          }}>
            {Array.from({ length: 8 }, (_, index) => (
              <option key={index + 1} value={index + 1}>Абонент {index + 1}</option>
            ))}
          </select>
          {standStatus && <p className="session-status" role="status">{standStatus}</p>}
          {!standToken && <button className="quick" onClick={() => setLoginAttempt((value) => value + 1)}>Повторить вход</button>}
        </div>
      )}

      <Chat key={`${sessionId}:${loginAttempt}:${entryRevision}:${Boolean(sessionToken)}`}
        ready={Boolean(sessionToken)}
        liveStand={standMode || runtime?.mode === 'stand'}
        sessionToken={sessionToken} />
    </main>
  );
}

createRoot(document.getElementById('root')).render(<App />);
