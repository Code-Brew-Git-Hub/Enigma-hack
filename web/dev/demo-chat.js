import { randomUUID } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { internetFixtureResult, internetSnapshots } from './internet-fixtures.js';

const scenarios = {
  'баланс 125,50': 12550,
  'баланс недоступен': null,
};

const reply = (label, text) => ({ kind: 'reply', label, text });
const balanceAction = reply('Баланс', 'Сколько денег осталось?');
const internetAction = reply('Интернет', 'Не работает интернет');
const trafficAction = reply('Остаток интернета', 'Сколько осталось интернета?');
const chargesAction = reply('Списания', 'За что вчера сняли 100 ₽?');

function internetSnapshotFor(question) {
  if (question === 'интернет: не хватает данных') return internetSnapshots.unknownBillingStatus;
  if (/не работает ин(?:терн)?ет|ин(?:терн)?ет не работает|не грузит ин(?:терн)?ет/u.test(question)) {
    return internetSnapshots.branch3;
  }
  return null;
}

function scenarioFor(question, session) {
  if (question === 'сколько осталось интернета?') {
    return { decision: 'self', message: 'Остаток интернета — 0 ГБ.' };
  }

  if (question === 'передать оператору') {
    return { decision: 'handoff', message: 'Передано оператору.' };
  }

  if (question === 'посмотреть условия отключения') {
    return {
      decision: 'self',
      message: 'Это учебная подписка. Условия отключения появятся после подключения каталога услуг.',
    };
  }

  if (question.includes('верните')) {
    return {
      decision: 'handoff',
      message: 'Могу передать запрос на возврат оператору.',
      actions: [{ kind: 'handoff', label: 'Передать оператору' }],
    };
  }

  if (/сняли|списали|списания/u.test(question)) {
    return {
      decision: 'self',
      message: 'Вчера списали 100 ₽ за подписку «Музыка».',
      cards: [{
        type: 'charge',
        title: 'Списание',
        details: [
          { label: 'Дата', value: '4 декабря' },
          { label: 'Сумма', value: '100 ₽' },
          { label: 'Услуга', value: 'Подписка «Музыка»' },
        ],
        actions: [{ kind: 'offer_details', label: 'Посмотреть условия отключения' }],
      }],
    };
  }

  if (question.includes('погод')) {
    return {
      decision: 'clarify',
      message: 'Я могу помочь с вопросами по Мотиву. Что проверить?',
      actions: [internetAction, chargesAction, balanceAction],
    };
  }

  if (question.replace(/[?!.]+$/u, '') === 'сколько осталось') {
    return {
      decision: 'clarify',
      message: 'Что проверить?',
      actions: [balanceAction, trafficAction],
    };
  }

  const amount = Object.hasOwn(scenarios, question) ? scenarios[question] : session.balance;
  return {
    decision: 'self',
    cards: [{ type: 'balance', title: 'Баланс', amount_kopecks: amount, currency: 'RUB' }],
  };
}

function sendJson(response, status, body) {
  response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
  response.end(JSON.stringify(body));
}

function invalidSession(response) {
  sendJson(response, 401, {
    error: { code: 'invalid_session', message: 'Сессия недействительна. Откройте чат заново.' },
  });
}

async function chat(request, response, sessionsByToken) {
  const match = /^Bearer ([^\s]+)$/i.exec(request.headers.authorization ?? '');
  const session = match && sessionsByToken.get(match[1]);
  if (!session) {
    request.resume();
    invalidSession(response);
    return;
  }

  request.setEncoding('utf8');
  let payload = '';
  for await (const chunk of request) {
    payload += chunk;
    if (payload.length > 8192) {
      sendJson(response, 413, { error: { code: 'request_too_large' } });
      return;
    }
  }

  let question;
  try {
    question = JSON.parse(payload).text.trim().toLowerCase();
  } catch {
    sendJson(response, 400, { error: { code: 'invalid_request' } });
    return;
  }

  if (question === 'сессия истекла') {
    invalidSession(response);
    return;
  }

  const snapshot = internetSnapshotFor(question);
  const result = snapshot ? internetFixtureResult(snapshot) : scenarioFor(question, session);
  let progress = 'Проверяю баланс…';
  if (snapshot) progress = 'Проверяю состояние интернета…';
  else if (result.cards?.[0]?.type === 'charge') progress = 'Проверяю списания…';
  else if (question === 'передать оператору') progress = 'Передаём оператору…';
  else if (!result.cards) progress = 'Обрабатываю запрос…';

  response.writeHead(200, {
    'Content-Type': 'application/x-ndjson; charset=utf-8',
    'Cache-Control': 'no-cache',
  });

  const turn_id = 'demo-' + randomUUID();
  const line = (seq, event) => JSON.stringify({ turn_id, seq, ...event }) + '\n';
  response.write(line(1, { type: 'accepted' }));
  await delay(120);
  if (response.destroyed) return;
  response.write(line(2, { type: 'progress', message: progress }));
  await delay(750);
  if (response.destroyed) return;

  if (question === 'ошибка биллинга') {
    response.end(line(3, {
      type: 'error',
      code: 'billing_unavailable',
      message: 'Не удалось получить баланс. Попробуйте позже.',
    }));
    return;
  }

  response.end(line(3, { type: 'result', ...result }));
}

export function demoChat() {
  return {
    name: 'enigma-demo-chat',
    apply: 'serve',
    configureServer(server) {
      const sessions = [
        { id: 'A', token: randomUUID(), balance: 0 },
        { id: 'B', token: randomUUID(), balance: 12550 },
      ];
      const sessionsByToken = new Map(sessions.map((session) => [session.token, session]));

      server.middlewares.use('/api/demo/sessions', (request, response, next) => {
        if (request.method !== 'GET') return next();
        response.setHeader('Cache-Control', 'no-store');
        sendJson(response, 200, sessions.map(({ id, token }) => ({ id, token })));
      });

      server.middlewares.use('/api/chat', (request, response, next) => {
        if (request.method !== 'POST') return next();
        void chat(request, response, sessionsByToken).catch((error) => response.destroy(error));
      });
    },
  };
}
