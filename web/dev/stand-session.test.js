import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'node:http';
import { standSession, standUrl } from './stand-session.js';

async function localServer(settings, remote, action) {
  let handler;
  standSession(settings, remote).configureServer({ middlewares: { use: (path, fn) => {
    assert.equal(path, '/api/local/session');
    handler = fn;
  } } });
  const server = createServer((request, response) => {
    request.url = '/'; // Connect strips the mounted middleware path.
    void handler(request, response);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  try { await action(`http://127.0.0.1:${server.address().port}/api/local/session`); }
  finally { await new Promise((resolve) => server.close(resolve)); }
}

test('local session performs only documented authentication and never exposes team credentials', async () => {
  const calls = [];
  await localServer({ MOTIV_CLIENT_ID: 'test-team', MOTIV_CLIENT_SECRET: 'test-secret' }, async (url, options) => {
    calls.push(url);
    assert.equal(url, standUrl + '/oauth/token');
    assert.equal(options.method, 'POST');
    assert.equal(options.redirect, 'error');
    assert.equal(options.body.get('username'), '9000000003');
    return Response.json({ access_token: 'synthetic-bearer', refresh_token: 'private-refresh' });
  }, async (url) => {
    const response = await fetch(url, { method: 'POST', body: JSON.stringify({ fixture: 3 }) });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { token: 'synthetic-bearer' });
  });
  assert.equal(calls.length, 1);
});

test('foreign origins, invalid fixtures and GET cannot reach stand authentication', async () => {
  await localServer({}, () => { throw new Error('Must not contact stand'); }, async (url) => {
    assert.equal((await fetch(url)).status, 405);
    assert.equal((await fetch(url, { method: 'POST', headers: { Origin: 'https://unrelated.invalid' },
      body: JSON.stringify({ fixture: 1 }) })).status, 403);
    assert.equal((await fetch(url, { method: 'POST', body: JSON.stringify({ fixture: 9 }) })).status, 400);
  });
});

test('authentication errors do not expose upstream messages or secrets', async () => {
  await localServer({ MOTIV_CLIENT_ID: 'test-team', MOTIV_CLIENT_SECRET: 'test-secret' },
    async () => new Response('private-upstream-data', { status: 401 }), async (url) => {
      const response = await fetch(url, { method: 'POST', body: JSON.stringify({ fixture: 1 }) });
      assert.equal(response.status, 503);
      assert.ok(!(await response.text()).includes('private-upstream-data'));
    });
});
