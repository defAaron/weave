import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import type { FastifyInstance } from 'fastify';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { buildApp, parseSubscribers, type LogEntry } from '../src/app.js';
import { mulberry32 } from '../src/prng.js';

interface Stub {
  server: Server;
  url: string;
  received: string[];
  status: number;
  delayMs: number;
}

async function startStub(): Promise<Stub> {
  const stub = { received: [] as string[], status: 200, delayMs: 0 } as Stub;
  stub.server = createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      if (req.method !== 'POST' || req.url !== '/events') {
        res.writeHead(404).end();
        return;
      }
      stub.received.push(body);
      setTimeout(() => {
        res.writeHead(stub.status, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ ok: stub.status < 300, n: stub.received.length }));
      }, stub.delayMs);
    });
  });
  await new Promise<void>((r) => stub.server.listen(0, '127.0.0.1', r));
  stub.url = `http://127.0.0.1:${(stub.server.address() as AddressInfo).port}`;
  return stub;
}

async function closedPortUrl(): Promise<string> {
  const s = createServer();
  await new Promise<void>((r) => s.listen(0, '127.0.0.1', r));
  const port = (s.address() as AddressInfo).port;
  await new Promise<void>((r) => s.close(() => r()));
  return `http://127.0.0.1:${port}`;
}

let stub: Stub;
let app: FastifyInstance;
let n = 0;

function envelope(type = 'OrderPlaced') {
  n++;
  const id = `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
  return { event_id: id, type, key: `key-${n}`, producer: 'order-service', occurred_at: new Date().toISOString(), payload: { order_id: `key-${n}` } };
}

async function deliver(sub: string, body: unknown) {
  const res = await app.inject({
    method: 'POST',
    url: `/deliver/${sub}`,
    headers: { 'content-type': 'application/json' },
    payload: typeof body === 'string' ? body : JSON.stringify(body),
  });
  return { status: res.statusCode, body: res.body };
}

async function setFaults(f: Record<string, unknown>) {
  const res = await app.inject({ method: 'POST', url: '/admin/faults', headers: { 'content-type': 'application/json' }, payload: JSON.stringify(f) });
  expect(res.statusCode).toBe(200);
}

const getStats = async () => (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
const getLog = async (): Promise<LogEntry[]> => (await app.inject({ method: 'GET', url: '/admin/log' })).json().entries;

async function waitFor(cond: () => Promise<boolean> | boolean, timeoutMs = 3000) {
  const start = Date.now();
  while (!(await cond())) {
    if (Date.now() - start > timeoutMs) throw new Error('waitFor timed out');
    await new Promise((r) => setTimeout(r, 10));
  }
}

beforeEach(async () => {
  stub = await startStub();
  app = buildApp({
    subscribers: { 'order-service': stub.url, 'payment-service': await closedPortUrl() },
    forwardTimeoutMs: 300,
  });
  await app.ready();
});

afterEach(async () => {
  await app.close();
  await new Promise<void>((r) => stub.server.close(() => r()));
});

describe('parseSubscribers', () => {
  it('parses name=url pairs and strips trailing slashes', () => {
    expect(parseSubscribers('a=http://a:1/, b=http://b:2')).toEqual({ a: 'http://a:1', b: 'http://b:2' });
  });
  it('rejects malformed entries', () => {
    expect(() => parseSubscribers('nourl')).toThrow();
    expect(() => parseSubscribers('a=not a url')).toThrow();
  });
});

describe('delivery without faults', () => {
  it('serves /healthz', async () => {
    expect((await app.inject({ method: 'GET', url: '/healthz' })).statusCode).toBe(200);
  });

  it('forwards the raw body once and relays status and body', async () => {
    const raw = '{"event_id":"e1","type":"OrderPlaced","key":"k1",  "payload":{"x":1}}';
    const r = await deliver('order-service', raw);
    expect(r.status).toBe(200);
    expect(JSON.parse(r.body)).toEqual({ ok: true, n: 1 });
    expect(stub.received).toEqual([raw]);
    const stats = await getStats();
    expect(stats).toMatchObject({ in_flight: 0, scheduled_replays: 0, forwarded: 1, dropped_before: 0, dropped_ack: 0, duplicated: 0, replays_delivered: 0, errors: 0 });
  });

  it('relays non-2xx subscriber statuses', async () => {
    stub.status = 500;
    expect((await deliver('order-service', envelope())).status).toBe(500);
    stub.status = 400;
    expect((await deliver('order-service', envelope())).status).toBe(400);
  });

  it('returns 404 for an unknown subscriber without forwarding', async () => {
    const r = await deliver('nobody', envelope());
    expect(r.status).toBe(404);
    expect((await deliver('__proto__', envelope())).status).toBe(404);
    expect(stub.received).toHaveLength(0);
  });

  it('returns 502 when the subscriber is unreachable', async () => {
    const r = await deliver('payment-service', envelope());
    expect(r.status).toBe(502);
    const [entry] = await getLog();
    expect(entry).toMatchObject({ subscriber: 'payment-service', status: null, response_status: 502, error: 'unreachable' });
    expect((await getStats()).errors).toBe(1);
  });

  it('returns 504 when the subscriber does not answer in time', async () => {
    stub.delayMs = 1000;
    const r = await deliver('order-service', envelope());
    expect(r.status).toBe(504);
    expect((await getLog())[0]).toMatchObject({ error: 'timeout', response_status: 504 });
  });

  it('logs envelope fields for every attempt', async () => {
    const env = envelope('StockReserved');
    await deliver('order-service', env);
    await deliver('order-service', 'not json');
    const log = await getLog();
    expect(log).toHaveLength(2);
    expect(log[0]).toMatchObject({ seq: 1, subscriber: 'order-service', event_id: env.event_id, type: 'StockReserved', key: env.key, fault: 'none', replay: false, status: 200 });
    expect(log[1]).toMatchObject({ seq: 2, event_id: null, type: null, key: null });
    const since = (await app.inject({ method: 'GET', url: '/admin/log?since=1' })).json().entries;
    expect(since.map((e: LogEntry) => e.seq)).toEqual([2]);
  });
});

describe('faults', () => {
  it('rejects invalid fault configs', async () => {
    for (const bad of [{ drop_ack_rate: -0.1 }, { seed: 'x' }, { delay_ms_max: 1.5 }]) {
      const res = await app.inject({ method: 'POST', url: '/admin/faults', headers: { 'content-type': 'application/json' }, payload: JSON.stringify(bad) });
      expect(res.statusCode).toBe(400);
    }
  });

  it('drop_before responds 504 quickly without forwarding', async () => {
    await setFaults({ seed: 1, drop_before_rate: 1 });
    const start = Date.now();
    const r = await deliver('order-service', envelope());
    expect(r.status).toBe(504);
    expect(Date.now() - start).toBeLessThan(200);
    expect(stub.received).toHaveLength(0);
    expect((await getLog())[0]).toMatchObject({ fault: 'drop_before', status: null, response_status: 504 });
    expect((await getStats()).dropped_before).toBe(1);
  });

  it('drop_ack forwards but returns 504', async () => {
    await setFaults({ seed: 1, drop_ack_rate: 1 });
    const r = await deliver('order-service', envelope());
    expect(r.status).toBe(504);
    expect(stub.received).toHaveLength(1);
    expect((await getLog())[0]).toMatchObject({ fault: 'drop_ack', status: 200, response_status: 504 });
    expect((await getStats()).dropped_ack).toBe(1);
  });

  it('duplicate relays normally and replays the same body later', async () => {
    await setFaults({ seed: 5, duplicate_rate: 1, replay_delay_ms_max: 100 });
    const env = envelope();
    const r = await deliver('order-service', env);
    expect(r.status).toBe(200);
    expect(stub.received).toHaveLength(1);
    const s1 = await getStats();
    expect(s1.duplicated).toBe(1);
    await waitFor(async () => (await getStats()).replays_delivered === 1);
    expect(stub.received).toEqual([JSON.stringify(env), JSON.stringify(env)]);
    const log = await getLog();
    expect(log.map((e) => [e.fault, e.replay])).toEqual([
      ['duplicate', false],
      ['none', true],
    ]);
    expect(log[1]).toMatchObject({ event_id: env.event_id, status: 200, response_status: null });
    const s2 = await getStats();
    expect(s2).toMatchObject({ in_flight: 0, scheduled_replays: 0 });
  });

  it('replays can arrive after later messages', async () => {
    // Pick a seed whose first replay delay draw (the 5th draw) is in the upper half of [0, 400].
    let seed = 1;
    while (true) {
      const r = mulberry32(seed);
      const u = Array.from({ length: 6 }, () => r());
      if (u[4] > 0.5) break;
      seed++;
    }
    await setFaults({ seed, duplicate_rate: 1, replay_delay_ms_max: 400 });
    const first = envelope();
    await deliver('order-service', first);
    expect((await getStats()).scheduled_replays).toBe(1);
    // Turning faults off does not cancel already scheduled replays.
    await setFaults({});
    const second = envelope();
    await deliver('order-service', second);
    await waitFor(() => stub.received.length === 3);
    expect(stub.received.map((b) => JSON.parse(b).event_id)).toEqual([first.event_id, second.event_id, first.event_id]);
  });

  it('counts in_flight during delays and scheduled replays until sent', async () => {
    await setFaults({ seed: 2, delay_ms_max: 0, duplicate_rate: 1, replay_delay_ms_max: 300 });
    stub.delayMs = 150;
    const pending = deliver('order-service', envelope());
    await waitFor(async () => (await getStats()).in_flight === 1);
    await pending;
    await waitFor(async () => {
      const s = await getStats();
      return s.in_flight === 0 && s.scheduled_replays === 0 && s.replays_delivered === 1;
    }, 3000);
  });

  it('delay_ms_max delays forwarding by a bounded amount', async () => {
    await setFaults({ seed: 3, delay_ms_max: 80 });
    const start = Date.now();
    for (let i = 0; i < 4; i++) expect((await deliver('order-service', envelope())).status).toBe(200);
    expect(Date.now() - start).toBeLessThan(4 * 80 + 300);
    expect(stub.received).toHaveLength(4);
  });

  it('produces the same fault sequence for the same seed and request sequence', async () => {
    async function run(seed: number) {
      await app.inject({ method: 'POST', url: '/admin/reset' });
      await setFaults({ seed, drop_before_rate: 0.3, drop_ack_rate: 0.3, duplicate_rate: 0.3, replay_delay_ms_max: 0 });
      for (let i = 0; i < 30; i++) await deliver('order-service', envelope());
      return (await getLog()).filter((e) => !e.replay).map((e) => e.fault);
    }
    const a = await run(11);
    const b = await run(11);
    const c = await run(23);
    expect(a).toEqual(b);
    expect(a).not.toEqual(c);
    expect(new Set(a)).toEqual(new Set(['none', 'drop_before', 'drop_ack', 'duplicate']));
  });

  it('selects faults with mulberry32 from the configured seed', async () => {
    await setFaults({ seed: 42, drop_before_rate: 0.25, drop_ack_rate: 0.25 });
    const rand = mulberry32(42);
    const expected: string[] = [];
    for (let i = 0; i < 20; i++) {
      const u = Array.from({ length: 6 }, () => rand());
      expected.push(u[0] < 0.25 ? 'drop_before' : u[1] < 0.25 ? 'drop_ack' : 'none');
    }
    for (let i = 0; i < 20; i++) await deliver('order-service', envelope());
    expect((await getLog()).map((e) => e.fault)).toEqual(expected);
  });

  it('reset clears faults, stats, log, and cancels scheduled replays', async () => {
    await setFaults({ seed: 9, duplicate_rate: 1, replay_delay_ms_max: 200 });
    // Force a replay delay > 0 by retrying until one is scheduled.
    for (let i = 0; i < 5 && (await getStats()).scheduled_replays === 0; i++) await deliver('order-service', envelope());
    expect((await getStats()).scheduled_replays).toBeGreaterThan(0);
    const received = stub.received.length;
    expect((await app.inject({ method: 'POST', url: '/admin/reset' })).statusCode).toBe(200);
    expect(await getStats()).toEqual({ in_flight: 0, scheduled_replays: 0, requests: 0, forwarded: 0, dropped_before: 0, dropped_ack: 0, duplicated: 0, replays_delivered: 0, errors: 0 });
    expect(await getLog()).toEqual([]);
    expect((await app.inject({ method: 'GET', url: '/admin/faults' })).json()).toMatchObject({ duplicate_rate: 0 });
    await new Promise((r) => setTimeout(r, 300));
    expect(stub.received.length).toBe(received);
  });
});
