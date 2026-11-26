// Observation-only subscriber tokens (SUBSCRIBER_TOKENS): the transport marks forwarded requests so
// an environment-owned subscriber can count events that bypassed it.
import { createServer, type IncomingHttpHeaders, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { afterEach, describe, expect, it } from 'vitest';
import { buildApp, parseSubscriberTokens, TOKEN_HEADER } from '../src/app.js';

const servers: Server[] = [];

async function recorder(): Promise<{ url: string; headers: IncomingHttpHeaders[] }> {
  const headers: IncomingHttpHeaders[] = [];
  const server = createServer((req, res) => {
    headers.push(req.headers);
    req.resume();
    req.on('end', () => res.writeHead(200, { 'content-type': 'application/json' }).end('{}'));
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  servers.push(server);
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, headers };
}

afterEach(async () => {
  await Promise.all(servers.splice(0).map((s) => new Promise<void>((r) => s.close(() => r()))));
});

const body = JSON.stringify({ event_id: 'e1', type: 'OrderConfirmed', key: 'k', payload: {} });

describe('subscriber tokens', () => {
  it('sends the token only to subscribers that have one', async () => {
    const a = await recorder();
    const b = await recorder();
    const app = buildApp({ subscribers: { a: a.url, b: b.url }, subscriberTokens: { a: 'secret-a' } });
    for (const sub of ['a', 'b']) {
      const res = await app.inject({ method: 'POST', url: `/deliver/${sub}`, headers: { 'content-type': 'application/json' }, payload: body });
      expect(res.statusCode).toBe(200);
    }
    expect(a.headers[0][TOKEN_HEADER]).toBe('secret-a');
    expect(b.headers[0][TOKEN_HEADER]).toBeUndefined();
    await app.close();
  });

  it('sends no token by default', async () => {
    const a = await recorder();
    const app = buildApp({ subscribers: { a: a.url } });
    await app.inject({ method: 'POST', url: '/deliver/a', headers: { 'content-type': 'application/json' }, payload: body });
    expect(a.headers[0][TOKEN_HEADER]).toBeUndefined();
    await app.close();
  });

  it('marks replays of duplicated deliveries too', async () => {
    const a = await recorder();
    const app = buildApp({ subscribers: { a: a.url }, subscriberTokens: { a: 't' } });
    await app.inject({ method: 'POST', url: '/admin/faults', headers: { 'content-type': 'application/json' }, payload: JSON.stringify({ seed: 1, duplicate_rate: 1 }) });
    await app.inject({ method: 'POST', url: '/deliver/a', headers: { 'content-type': 'application/json' }, payload: body });
    const start = Date.now();
    while (a.headers.length < 2 && Date.now() - start < 3000) await new Promise((r) => setTimeout(r, 10));
    expect(a.headers.map((h) => h[TOKEN_HEADER])).toEqual(['t', 't']);
    await app.close();
  });

  it('parses SUBSCRIBER_TOKENS', () => {
    expect(parseSubscriberTokens('')).toEqual({});
    expect(parseSubscriberTokens('order-service=abc, x=y=z')).toEqual({ 'order-service': 'abc', x: 'y=z' });
    expect(parseSubscriberTokens('order-service=')).toEqual({});
    expect(() => parseSubscriberTokens('broken')).toThrow();
  });
});
