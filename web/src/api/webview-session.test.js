import assert from 'node:assert/strict';
import test from 'node:test';
import { consumeWebViewToken } from './webview-session.js';

test('consumes WebView token and removes it from query and fragment while keeping other parameters', () => {
  let replacement;
  const token = consumeWebViewToken({ href: 'http://localhost/chat?token=query-secret&view=chat#token=fragment-secret&theme=dark' },
    { replaceState: (...args) => { replacement = args; } });
  assert.equal(token, 'fragment-secret');
  assert.equal(replacement[2], '/chat?view=chat#theme=dark');
  assert.ok(!replacement[2].includes('secret'));
});

test('a page with no token stays unauthenticated', () => {
  assert.equal(consumeWebViewToken({ href: 'http://localhost/' },
    { replaceState: () => { throw new Error('Must not modify unrelated URL'); } }), null);
});
