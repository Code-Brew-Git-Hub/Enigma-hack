// Development only. Never sends SMS, changes services, creates payments or reads profiles.
export const standUrl = 'https://hackathon.motivtelecom.ru';

export function standSession(settings, fetchToken = fetch) {
  return {
    name: 'local-readonly-stand-session',
    configureServer(server) {
      server.middlewares.use('/api/local/session', async (request, response) => {
        response.setHeader('Cache-Control', 'no-store');
        response.setHeader('Content-Type', 'application/json');
        const reply = (status, data) => {
          response.statusCode = status;
          response.end(JSON.stringify(data));
        };
        const host = request.headers.host;
        if (!/^(127\.0\.0\.1|localhost):\d+$/.test(host || '') ||
            (request.headers.origin && request.headers.origin !== `http://${host}`)) {
          reply(403, { message: 'Доступ разрешён только с локальной страницы.' });
          return;
        }
        if (request.method !== 'POST' || request.url !== '/') {
          reply(405, { message: 'Метод недоступен.' });
          return;
        }
        try {
          let text = '';
          for await (const chunk of request) {
            text += chunk;
            if (text.length > 1024) throw new Error('Request too large');
          }
          const { fixture } = JSON.parse(text);
          if (!Number.isInteger(fixture) || fixture < 1 || fixture > 8) {
            reply(400, { message: 'Выберите учебного абонента.' });
            return;
          }
          if (!settings.MOTIV_CLIENT_ID || !settings.MOTIV_CLIENT_SECRET) {
            reply(503, { message: 'Не настроен доступ к учебному стенду.' });
            return;
          }
          const auth = Buffer.from(`${settings.MOTIV_CLIENT_ID}:${settings.MOTIV_CLIENT_SECRET}`).toString('base64');
          const result = await fetchToken(`${standUrl}/oauth/token`, {
            method: 'POST', redirect: 'error', signal: AbortSignal.timeout(15000),
            headers: { Authorization: `Basic ${auth}`, 'Content-Type': 'application/x-www-form-urlencoded' },
            body: new URLSearchParams({ grant_type: 'password', username: `900000000${fixture}`, password: 'motiv2026' }),
          });
          if (!result.ok) throw new Error('Stand authentication failed');
          const data = await result.json();
          if (typeof data.access_token !== 'string' || !data.access_token) throw new Error('Invalid token');
          reply(200, { token: data.access_token });
        } catch {
          reply(503, { message: 'Не удалось войти на учебный стенд. Попробуйте ещё раз.' });
        }
      });
    },
  };
}
