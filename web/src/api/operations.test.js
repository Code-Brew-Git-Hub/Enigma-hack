import assert from 'node:assert/strict';
import test from 'node:test';
import { formatGigabytes, formatBillingDate, newConversationId, operationRequest } from './operations.js';

test('preserves decimal GB without guessing the byte base', () => {
  assert.equal(formatGigabytes('22.800000001'), '22,800000001\u00a0ГБ');
  assert.equal(formatGigabytes('0'), '0\u00a0ГБ');
  for (const invalid of [null, 0, 'NaN', '-1', 'Infinity', '1e6']) assert.equal(formatGigabytes(invalid), 'Остаток недоступен');
});

test('dates remain literal calendar dates and unknown dates are explicit', () => {
  assert.equal(formatBillingDate('2026-12-23'), '23.12.2026');
  for (const invalid of [null, '2026-02-30', '12/23/26']) assert.equal(formatBillingDate(invalid), 'Дата недоступна');
});

test('each new entry gets an independent UUID, including LAN HTTP without randomUUID', () => {
  const first = newConversationId();
  assert.match(first, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/u);
  assert.notEqual(newConversationId(), first);
});

test('operation requests bind conversation and token and never retry a failed POST', async () => {
  const original = globalThis.fetch;
  let count = 0;
  globalThis.fetch = async (path, options) => {
    count++;
    assert.equal(path, '/api/offers/example/code');
    assert.equal(options.headers.Authorization, 'Bearer synthetic-token');
    assert.equal(options.headers['X-Conversation-ID'], 'conversation');
    assert.equal(options.body, '{"code":"123456"}');
    throw new Error('lost response');
  };
  try {
    await assert.rejects(operationRequest('/api/offers/example/code', 'synthetic-token', 'conversation', { code: '123456' }));
    assert.equal(count, 1);
  } finally { globalThis.fetch = original; }
});
