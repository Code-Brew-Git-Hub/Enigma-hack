const streamType = 'application/x-ndjson';

export class ChatError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

function invalidStream() {
  return new ChatError('invalid_response', 'Ответ оборвался или пришёл в неверном формате. Попробуйте ещё раз.');
}

function parseEvent(line) {
  if (line.length > 65536) throw invalidStream();
  let event;
  try {
    event = JSON.parse(line);
  } catch {
    throw invalidStream();
  }

  if (
    !event || typeof event.turn_id !== 'string' || !event.turn_id ||
    !Number.isSafeInteger(event.seq) || event.seq < 1 ||
    !['accepted', 'progress', 'result', 'error'].includes(event.type)
  ) {
    throw invalidStream();
  }

  return event;
}

export async function* readChatEvents(body) {
  if (!body?.getReader) throw invalidStream();

  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let pending = '';
  let turnId;
  let previousSeq = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      try {
        pending += decoder.decode(value, { stream: !done });
      } catch {
        throw invalidStream();
      }
      const lines = pending.split('\n');
      pending = done ? '' : lines.pop();

      for (const line of lines) {
        if (!line.trim()) continue;
        const event = parseEvent(line);
        turnId ??= event.turn_id;
        if (event.turn_id !== turnId || event.seq <= previousSeq) throw invalidStream();
        previousSeq = event.seq;
        yield event;
        if (event.type === 'result' || event.type === 'error') return;
      }

      if (done || pending.length > 65536) throw invalidStream();
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export async function* requestChat(payload, signal, sessionToken) {
  const headers = { 'Content-Type': 'application/json', Accept: streamType };
  if (sessionToken) headers.Authorization = 'Bearer ' + sessionToken;

  const response = await fetch('/api/chat', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
    body: JSON.stringify(typeof payload === 'string' ? { text: payload } : payload),
    signal,
  });

  if (response.status === 401) {
    const data = await response.json().catch(() => null);
    throw new ChatError(
      'invalid_session',
      typeof data?.error?.message === 'string'
        ? data.error.message
        : 'Сессия недействительна. Откройте чат заново.',
    );
  }
  if (!response.ok) {
    if (response.status === 503) {
      throw new ChatError('billing_unavailable', 'Данные счёта временно недоступны. Попробуйте позже.');
    }
    throw new ChatError('http_error', 'Чат временно недоступен. Попробуйте ещё раз.');
  }
  if (!response.headers.get('content-type')?.toLowerCase().includes(streamType)) {
    throw invalidStream();
  }

  yield* readChatEvents(response.body);
}

const integers = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });

export function formatBalance(kopecks) {
  if (!Number.isSafeInteger(kopecks)) return 'Баланс недоступен';

  const absolute = Math.abs(kopecks);
  const fraction = absolute % 100;
  const amount = integers.format(Math.trunc(absolute / 100));
  const decimals = fraction ? ',' + String(fraction).padStart(2, '0') : '';
  return (kopecks < 0 ? '−' : '') + amount + decimals + '\u00a0₽';
}

export function formatPackage(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return 'Остаток недоступен';

  const gigabyte = 1_000_000_000;
  const amount = integers.format(Math.floor(bytes / gigabyte));
  const fraction = String(bytes % gigabyte).padStart(9, '0').replace(/0+$/, '');
  return amount + (fraction ? ',' + fraction : '') + '\u00a0ГБ';
}
