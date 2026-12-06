import assert from 'node:assert/strict';
import test from 'node:test';
import { diagnosisCardMessage } from './internet-diagnosis.js';

test('links the allowlist diagnosis to the official Motiv page', () => {
  const next_step_url = 'https://whitelist.motivtelecom.ru/';
  assert.equal(diagnosisCardMessage({ reason: 1, next_step_url }, false).next_step_url, next_step_url);
  assert.equal(diagnosisCardMessage({ reason: 2, next_step_url }, false).next_step_url, undefined);
  assert.equal(diagnosisCardMessage({ reason: 1, next_step_url: 'https://example.com' }, false).next_step_url, undefined);
});

const complete = {
  type: 'diagnosis',
  title: 'Абонплата не списалась',
  reason: 3,
  top_up_kopecks: 5001,
  currency: 'RUB',
  next_step_text: 'Пополните счёт минимум на 50,01 ₽. Затем включите и выключите авиарежим.',
};

test('maps a published diagnosis preview card with a local-only action', () => {
  const message = diagnosisCardMessage(complete, true);
  assert.equal(message.title, complete.title);
  assert.equal(message.minimum_top_up_kopecks, 5001);
  assert.equal(message.next_step, 'После пополнения включите и выключите авиарежим.');
  assert.deepEqual(message.actions, [{ kind: 'demo_top_up', label: 'Пополнить счёт' }]);
  assert.equal(diagnosisCardMessage(complete, false).actions, undefined);
});

test('maps an incomplete preview without a payment amount or button', () => {
  const card = {
    ...complete,
    title: 'Причина пока не определена',
    reason: null,
    top_up_kopecks: null,
    next_step_text: 'Статус списания недоступен.',
  };

  assert.deepEqual(diagnosisCardMessage(card, true), {
    type: 'diagnosis',
    title: card.title,
    next_step: card.next_step_text,
  });
  assert.equal(diagnosisCardMessage({ ...card, top_up_kopecks: 5001 }, true).actions, undefined);
});
