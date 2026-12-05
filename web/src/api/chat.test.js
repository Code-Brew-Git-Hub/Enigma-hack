import assert from 'node:assert/strict';
import test from 'node:test';
import { formatBalance, formatPackage, readChatEvents, requestChat } from './chat.js';

const accepted = { turn_id: 'a', seq: 1, type: 'accepted' };
const progress = { turn_id: 'a', seq: 2, type: 'progress', message: 'Проверяю баланс…' };
const result = { turn_id: 'a', seq: 3, type: 'result', cards: [{ amount_kopecks: 0 }] };
const encoder = new TextEncoder();
const line = (event) => encoder.encode(JSON.stringify(event) + '\n');

test('formats exact decimal gigabytes and distinguishes zero from missing data', () => {
  assert.equal(formatPackage(2_500_000_000), '2,5\u00a0ГБ');
  assert.equal(formatPackage(1), '0,000000001\u00a0ГБ');
  assert.equal(formatPackage(Number.MAX_SAFE_INTEGER), '9\u00a0007\u00a0199,254740991\u00a0ГБ');
  assert.equal(formatPackage(0), '0\u00a0ГБ');
  assert.equal(formatPackage(null), 'Остаток недоступен');
  assert.equal(formatPackage(-1), 'Остаток недоступен');
});

test('decodes split UTF-8 before the result is available', async () => {
  let controller;
  const body = new ReadableStream({ start(value) { controller = value; } });
  const reader = readChatEvents(body);
  const bytes = line(progress);
  const split = bytes.findIndex((byte) => byte >= 128) + 1;
  controller.enqueue(line(accepted));
  controller.enqueue(bytes.slice(0, split));
  controller.enqueue(bytes.slice(split));
  assert.deepEqual((await reader.next()).value, accepted);
  assert.deepEqual((await reader.next()).value, progress);
  controller.enqueue(encoder.encode(JSON.stringify(result)));
  controller.close();
  assert.deepEqual((await reader.next()).value, result);
  assert.equal((await reader.next()).done, true);
});

test('rejects a missing terminal event and a mismatched turn', async () => {
  for (const events of [[accepted], [accepted, { ...result, turn_id: 'b' }]]) {
    const body = new ReadableStream({
      start(controller) {
        for (const event of events) controller.enqueue(line(event));
        controller.close();
      },
    });
    await assert.rejects(async () => {
      for await (const event of readChatEvents(body)) assert.equal(event.type, 'accepted');
    }, { code: 'invalid_response' });
  }
});

test('sends only text and handles a JSON session error before the stream', async (context) => {
  context.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/chat');
    assert.equal(options.method, 'POST');
    assert.equal(new Headers(options.headers).has('Authorization'), false);
    assert.deepEqual(JSON.parse(options.body), { text: 'скока денег осталось' });
    return Response.json({
      error: { code: 'invalid_session', message: 'Сессия недействительна. Откройте чат заново.' },
    }, { status: 401 });
  });
  const request = requestChat('скока денег осталось');
  await assert.rejects(request.next(), {
    code: 'invalid_session',
    message: 'Сессия недействительна. Откройте чат заново.',
  });
});

test('sends the supplied session only in the Bearer header', async (context) => {
  const token = globalThis.crypto.randomUUID();
  context.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/chat');
    assert.equal(new Headers(options.headers).get('Authorization'), 'Bearer ' + token);
    assert.deepEqual(JSON.parse(options.body), { text: 'Проверить баланс' });
    return new Response(line(result), { headers: { 'Content-Type': 'application/x-ndjson' } });
  });

  const events = [];
  for await (const event of requestChat('Проверить баланс', undefined, token)) events.push(event);
  assert.deepEqual(events, [result]);
});

test('formats kopecks, including zero, a missing balance and an invalid value', () => {
  assert.equal(formatBalance(0), '0\u00a0₽');
  assert.equal(formatBalance(12550), '125,50\u00a0₽');
  assert.equal(formatBalance(5001), '50,01\u00a0₽');
  assert.equal(formatBalance(-15), '−0,15\u00a0₽');
  assert.equal(formatBalance(null), 'Баланс недоступен');
  assert.equal(formatBalance(1.5), 'Баланс недоступен');
});

test('rejects invalid UTF-8 and oversized complete frames', async () => {
  for (const bytes of [new Uint8Array([0xff]),
    encoder.encode(JSON.stringify({ ...result, message: 'x'.repeat(65537) }) + '\n')]) {
    let cancelled = false;
    const body = new ReadableStream({
      start(controller) { controller.enqueue(bytes); },
      cancel() { cancelled = true; },
    });
    await assert.rejects(async () => {
      for await (const event of readChatEvents(body)) assert.fail('Invalid frame was yielded');
    }, { code: 'invalid_response' });
    assert.equal(cancelled, true);
  }
});

test('a 503 is shown as billing unavailability without exposing the upstream body', async (context) => {
  context.mock.method(globalThis, 'fetch', async () => new Response('private-provider-details', { status: 503 }));
  await assert.rejects(requestChat('баланс').next(), {
    code: 'billing_unavailable', message: 'Данные счёта временно недоступны. Попробуйте позже.',
  });
});

test('sends charge selection by IDs in the same Bearer session', async (context) => {
  const token = globalThis.crypto.randomUUID();
  const choice = { charge_selection: { choice_set_id: 'demo-set-1', operation_id: 'demo-charge-2' } };
  context.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/chat');
    assert.equal(options.method, 'POST');
    assert.equal(new Headers(options.headers).get('Authorization'), 'Bearer ' + token);
    assert.deepEqual(JSON.parse(options.body), choice);
    return new Response(line(result), { headers: { 'Content-Type': 'application/x-ndjson' } });
  });

  const events = [];
  for await (const event of requestChat(choice, undefined, token)) events.push(event);
  assert.deepEqual(events, [result]);
});
