import { randomUUID } from 'node:crypto';
import { demoChargeEvent } from './demo-charges.js';
import { setTimeout as delay } from 'node:timers/promises';
import { internetFixtureResult, internetSnapshots } from './internet-fixtures.js';

const scenarios = {
  'баланс 125,50': 12550,
  'баланс недоступен': null,
};

const packageScenarios = {
  'сколько осталось интернета': 2_500_000_000,
  'остаток интернета: ноль': 0,
  'остаток интернета недоступен': null,
};

const reply = (label, text) => ({ kind: 'reply', label, text });
const handoffScenarios = {
  'передать оператору': { status: 'accepted', message: 'Обращение передано оператору' },
  'передача оператору: отказ': { status: 'rejected', message: 'Не удалось передать обращение' },
  'передача оператору: тайм-аут': { status: 'unknown', message: 'Передача обращения не подтверждена' },
};

const demoServiceRequests = {
  'подключить услугу': { action: 'activate', outcome: 'accepted' },
  'отключить услугу': { action: 'deactivate', outcome: 'accepted' },
  'посмотреть условия отключения': { action: 'deactivate', outcome: 'accepted' },
  'подключить услугу: отказ': { action: 'activate', outcome: 'rejected' },
  'подключить услугу: неизвестный исход': { action: 'activate', outcome: 'unknown' },
};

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
  const packageQuestion = question.replace(/[?!.]+$/u, '');
  if (Object.hasOwn(packageScenarios, packageQuestion)) {
    return {
      decision: 'self',
      cards: [{
        type: 'package',
        title: 'Остаток интернет-пакета',
        remaining_internet_bytes: packageScenarios[packageQuestion],
      }],
    };
  }

  if (Object.hasOwn(handoffScenarios, question)) {
    const { status, message } = handoffScenarios[question];
    const handoff = { status };
    if (status === 'accepted') handoff.id = 'demo-' + randomUUID().slice(0, 8);
    return { decision: 'handoff', message, handoff };
  }

  if (Object.hasOwn(demoServiceRequests, packageQuestion)) {
    const { action, outcome } = demoServiceRequests[packageQuestion];
    const terms = action === 'activate'
      ? 'Подписка на музыку. В учебном сценарии оплата предусмотрена раз в месяц.'
      : 'После учебного отключения новые списания за подписку прекратятся.';
    return {
      decision: 'self',
      cards: [{ type: 'demo_service_offer', action, outcome, name: 'Музыка', priceKopecks: 7900, terms }],
    };
  }

  if (packageQuestion === 'мой тариф и дата списания' || packageQuestion === 'мой тариф') {
    return {
      decision: 'self',
      cards: [{
        type: 'demo_account_summary',
        title: 'Тариф и дата списания',
        details: [
          { label: 'Тариф', value: 'Учебный тариф' },
          { label: 'Абонплата', value: '350 ₽ в месяц' },
          { label: 'Следующее списание', value: '20.12.2026' },
        ],
      }],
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

  let question = '';
  let selection;
  try {
    const body = JSON.parse(payload);
    if (typeof body.text === 'string') {
      question = body.text.trim().toLowerCase();
    } else {
      selection = body.charge_selection;
      if (typeof selection?.choice_set_id !== 'string' || !selection.choice_set_id.trim()
        || typeof selection.operation_id !== 'string' || !selection.operation_id.trim()) {
        throw new TypeError('Invalid charge selection');
      }
    }
  } catch {
    sendJson(response, 400, { error: { code: 'invalid_request' } });
    return;
  }

  if (question === 'сессия истекла') {
    invalidSession(response);
    return;
  }

  const snapshot = internetSnapshotFor(question);
  const charge = demoChargeEvent(question.replace(/[?!.]+$/u, ''), selection, session);
  const result = charge ?? (snapshot ? internetFixtureResult(snapshot) : scenarioFor(question, session));
  const packageReadFailed = question === 'ошибка чтения пакета';
  let progress = 'Проверяю баланс…';
  if (snapshot) progress = 'Проверяю состояние интернета…';
  else if (packageReadFailed || result.cards?.[0]?.type === 'package') progress = 'Проверяю остаток интернета…';
  else if (charge || result.cards?.[0]?.type === 'charge') progress = 'Проверяю списания…';
  else if (result.handoff) progress = 'Передаём обращение оператору…';
  else if (result.cards?.[0]?.type === 'demo_service_offer') progress = 'Проверяю условия услуги…';
  else if (result.cards?.[0]?.type === 'demo_account_summary') progress = 'Проверяю данные тарифа…';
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

  if (question === 'ошибка биллинга' || packageReadFailed) {
    response.end(line(3, {
      type: 'error',
      code: 'billing_unavailable',
      message: packageReadFailed
        ? 'Не удалось получить остаток пакета. Попробуйте позже.'
        : 'Не удалось получить баланс. Попробуйте позже.',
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
