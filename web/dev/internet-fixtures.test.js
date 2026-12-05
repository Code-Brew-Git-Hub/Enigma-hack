import assert from 'node:assert/strict';
import test from 'node:test';
import { internetDiagnosisMessage } from '../src/api/internet-diagnosis.js';
import { internetFixtureResult, internetSnapshots } from './internet-fixtures.js';

test('branch 3 and the incomplete snapshot differ only in billing status', () => {
  const { branch3, unknownBillingStatus } = internetSnapshots;
  assert.equal(branch3.billing_status, 3);
  assert.deepEqual(unknownBillingStatus, { ...branch3, billing_status: null });
});

test('branch 3 displays the amount from the server with a demo-only button', () => {
  const { branch3 } = internetSnapshots;
  const complete = internetFixtureResult(branch3);
  assert.equal(complete.decision, 'self');
  assert.equal(complete.diagnosis.reason, 3);
  assert.equal(complete.diagnosis.top_up_kopecks, 5001);
  assert.equal(complete.diagnosis.top_up_kopecks, branch3.subscription_fee_kopecks - branch3.balance_kopecks + 1);

  const card = internetDiagnosisMessage(complete.diagnosis, true);
  assert.equal(card.title, 'Абонплата не списалась');
  assert.equal(card.minimum_top_up_kopecks, 5001);
  assert.match(card.next_step, /авиарежим/);
  assert.deepEqual(card.actions, [{ kind: 'demo_top_up', label: 'Пополнить счёт' }]);
  assert.equal(internetDiagnosisMessage(complete.diagnosis).actions, undefined);
});

test('a missing status displays only an explanation, even if a stale amount is supplied', () => {
  const incomplete = internetFixtureResult(internetSnapshots.unknownBillingStatus);
  assert.equal(incomplete.decision, 'clarify');
  assert.equal(incomplete.diagnosis.reason, null);
  assert.equal(incomplete.diagnosis.missing_fact, 'billing_status');
  assert.deepEqual(internetDiagnosisMessage({ ...incomplete.diagnosis, top_up_kopecks: 5001 }, true), {
    type: 'assistant',
    text: 'Не удалось определить причину. Не удалось проверить статус списания абонплаты.',
  });
});
