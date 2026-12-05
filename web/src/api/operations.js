import { ChatError } from './chat.js';

export function newConversationId() {
  if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export async function operationRequest(path, token, conversation, body, signal) {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { Authorization: `Bearer ${token}`, 'X-Conversation-ID': conversation, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body), signal, cache: 'no-store',
  });
  if (response.status === 401) throw new ChatError('invalid_session', 'Сессия истекла. Откройте чат заново.');
  if (!response.ok) throw new ChatError('operation_failed', 'Операция недоступна. Обновите условия или проверьте соединение.');
  return response.json();
}

export function formatGigabytes(value) {
  if (typeof value !== 'string' || value.length > 100 || !/^\d+(?:\.\d+)?$/u.test(value)) return 'Остаток недоступен';
  const [whole, fraction = ''] = value.split('.');
  const tail = fraction.replace(/0+$/, '');
  return whole.replace(/^0+(?=\d)/u, '') + (tail ? ',' + tail : '') + '\u00a0ГБ';
}

export function formatBillingDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/u.test(value)) return 'Дата недоступна';
  const parsed = new Date(value + 'T00:00:00Z');
  if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== value) return 'Дата недоступна';
  return value.split('-').reverse().join('.');
}
