// Integration tests against a real PostgreSQL. They run only when TEST_DATABASE_URL is set to a
// connection string for a role that may create databases, e.g.
//   TEST_DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres npm test -w services/order-service
// Each test gets a fresh database, which is dropped afterwards.

import { spawn, type ChildProcess } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { fileURLToPath } from 'node:url';
import pg from 'pg';
import { afterEach, describe, expect, it } from 'vitest';
import type { Config } from '../src/config.js';
import { eventId, type Envelope } from '../src/events.js';
import { startService, type RunningService } from '../src/service.js';

const ADMIN_URL = process.env.TEST_DATABASE_URL;
const SERVICE_DIR = fileURLToPath(new URL('..', import.meta.url));

// ---------- helpers ----------

async function createDatabase(): Promise<{ url: string; drop: () => Promise<void> }> {
  const name = `order_test_${randomUUID().replace(/-/g, '')}`;
  const admin = new pg.Client({ connectionString: ADMIN_URL });
  await admin.connect();
  await admin.query(`CREATE DATABASE ${name}`);
  await admin.end();
  const url = new URL(ADMIN_URL!);
  url.pathname = `/${name}`;
  return {
    url: url.toString(),
    drop: async () => {
      const c = new pg.Client({ connectionString: ADMIN_URL });
      await c.connect();
      await c.query(`DROP DATABASE IF EXISTS ${name} WITH (FORCE)`);
      await c.end();
    },
  };
}

/** A stand-in for event-delivery's POST /publish that records what it accepts. */
class StubEventDelivery {
  status = 202;
  readonly accepted: Envelope[] = [];
  attempts = 0;
  private server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      this.attempts++;
      if (req.method === 'POST' && req.url === '/publish' && this.status === 202) {
        const env = JSON.parse(body) as Envelope;
        if (!this.accepted.some((e) => e.event_id === env.event_id)) this.accepted.push(env);
      }
      res.writeHead(req.url === '/publish' ? this.status : 404, {
        'content-type': 'application/json',
      });
      res.end('{}');
    });
  });
  url = '';

  async start(): Promise<this> {
    await new Promise<void>((r) => this.server.listen(0, '127.0.0.1', r));
    this.url = `http://127.0.0.1:${(this.server.address() as AddressInfo).port}`;
    return this;
  }
  async stop(): Promise<void> {
    this.server.closeAllConnections();
    await new Promise<void>((r) => this.server.close(() => r()));
  }
  types(orderId: string): string[] {
    return this.accepted.filter((e) => e.key === orderId).map((e) => e.type);
  }
}

function config(databaseUrl: string, eventDeliveryUrl: string): Config {
  return { port: 0, host: '127.0.0.1', databaseUrl, eventDeliveryUrl, logLevel: 'silent' };
}

async function waitFor<T>(fn: () => Promise<T | undefined | false>, timeoutMs = 10_000): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = await fn();
    if (value) return value as T;
    if (Date.now() > deadline) throw new Error('timed out waiting for condition');
    await new Promise((r) => setTimeout(r, 50));
  }
}

async function http_(
  base: string,
  method: string,
  path: string,
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<{ status: number; body: any }> {
  const res = await fetch(`${base}${path}`, {
    method,
    headers: body === undefined ? headers : { 'content-type': 'application/json', ...headers },
    body: body === undefined ? undefined : typeof body === 'string' ? body : JSON.stringify(body),
  });
  const text = await res.text();
  return { status: res.status, body: text ? JSON.parse(text) : null };
}

const ORDER = { customer_id: 'cust-1', sku: 'SKU-1', quantity: 2, amount_minor: 1999, currency: 'EUR' };

function envelope(type: string, orderId: string, payload: Record<string, unknown> = {}) {
  return {
    event_id: eventId(type, orderId),
    type,
    key: orderId,
    producer: type.startsWith('Payment') ? 'payment-service' : 'inventory-service',
    occurred_at: new Date().toISOString(),
    payload: { order_id: orderId, ...payload },
  };
}

// ---------- tests ----------

describe.skipIf(!ADMIN_URL)('order-service against PostgreSQL', () => {
  const cleanups: (() => Promise<void>)[] = [];
  afterEach(async () => {
    while (cleanups.length) await cleanups.pop()!().catch(() => undefined);
  });

  async function setup(stubStatus = 202) {
    const db = await createDatabase();
    cleanups.push(db.drop);
    const stub = await new StubEventDelivery().start();
    stub.status = stubStatus;
    cleanups.push(() => stub.stop());
    const svc = await startOrder(db.url, stub.url);
    return { db, stub, svc, base: svc.url };
  }

  async function startOrder(dbUrl: string, stubUrl: string): Promise<RunningService> {
    const svc = await startService(config(dbUrl, stubUrl), {
      logLevel: false,
      publisherPollIntervalMs: 50,
    });
    await svc.ready;
    let stopped = false;
    const stop = svc.stop.bind(svc);
    svc.stop = async () => {
      if (stopped) return;
      stopped = true;
      await stop();
    };
    cleanups.push(() => svc.stop());
    return svc;
  }

  async function placeOrder(base: string, body = ORDER, headers: Record<string, string> = {}) {
    const res = await http_(base, 'POST', '/v1/orders', body, headers);
    expect(res.status).toBe(201);
    return res.body.order_id as string;
  }

  async function adminOrder(base: string, orderId: string) {
    const res = await http_(base, 'GET', '/admin/orders');
    return res.body.orders.find((o: any) => o.order_id === orderId);
  }

  it('creates an order, serves the legacy shape, and publishes OrderPlaced from the outbox', async () => {
    const { base, stub } = await setup();
    expect((await http_(base, 'GET', '/healthz')).status).toBe(200);

    const created = await http_(base, 'POST', '/v1/orders', { ...ORDER, extra: 'ignored' });
    expect(created.status).toBe(201);
    expect(Object.keys(created.body).sort()).toEqual(['order_id', 'status']);
    expect(created.body.status).toBe('PENDING');
    const orderId = created.body.order_id as string;
    expect(orderId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);

    const got = await http_(base, 'GET', `/v1/orders/${orderId}`);
    expect(got.status).toBe(200);
    expect(Object.keys(got.body).sort()).toEqual(
      [
        'amount_minor',
        'cancel_reason',
        'created_at',
        'currency',
        'customer_id',
        'order_id',
        'quantity',
        'sku',
        'status',
        'updated_at',
      ].sort(),
    );
    expect(got.body).toMatchObject({ ...ORDER, order_id: orderId, status: 'PENDING', cancel_reason: null });
    expect(new Date(got.body.created_at).toISOString()).toBe(got.body.created_at);

    await waitFor(async () => stub.accepted.length === 1);
    const [placed] = stub.accepted;
    expect(placed).toEqual({
      event_id: eventId('OrderPlaced', orderId),
      type: 'OrderPlaced',
      key: orderId,
      producer: 'order-service',
      occurred_at: expect.any(String),
      payload: { order_id: orderId, sku: 'SKU-1', quantity: 2, amount_minor: 1999, currency: 'EUR' },
    });
    await waitFor(async () => (await http_(base, 'GET', '/admin/outbox')).body.pending === 0);

    const admin = await adminOrder(base, orderId);
    expect(admin).toMatchObject({ state: 'PENDING', status: 'PENDING', reservation_id: null });
  });

  it('rejects invalid input with 400 {"error"} and answers 404 for unknown orders', async () => {
    const { base } = await setup();
    for (const body of [
      { ...ORDER, quantity: 0 },
      { ...ORDER, amount_minor: 19.99 },
      { ...ORDER, sku: 'bad sku' },
      { ...ORDER, currency: 'eur' },
      'not json{',
      '[1,2]',
    ]) {
      const res = await http_(base, 'POST', '/v1/orders', body);
      expect(res.status).toBe(400);
      expect(typeof res.body.error).toBe('string');
    }
    const unknown = randomUUID();
    expect((await http_(base, 'GET', `/v1/orders/${unknown}`)).status).toBe(404);
    expect((await http_(base, 'POST', `/v1/orders/${unknown}/cancel`)).status).toBe(404);
    expect((await http_(base, 'GET', '/admin/orders')).body.orders).toEqual([]);
  });

  it('implements Idempotency-Key semantics, including concurrent retries', async () => {
    const { base } = await setup();
    const first = await http_(base, 'POST', '/v1/orders', ORDER, { 'Idempotency-Key': 'k-1' });
    expect(first.status).toBe(201);
    const again = await http_(base, 'POST', '/v1/orders', ORDER, { 'Idempotency-Key': 'k-1' });
    expect(again).toEqual({ status: 200, body: { order_id: first.body.order_id, status: 'PENDING' } });
    const changed = await http_(base, 'POST', '/v1/orders', { ...ORDER, quantity: 3 }, {
      'Idempotency-Key': 'k-1',
    });
    expect(changed.status).toBe(409);
    expect(changed.body.error).toBe('idempotency_key_reused');

    const results = await Promise.all(
      Array.from({ length: 10 }, () =>
        http_(base, 'POST', '/v1/orders', ORDER, { 'Idempotency-Key': 'k-concurrent' }),
      ),
    );
    expect(results.filter((r) => r.status === 201)).toHaveLength(1);
    expect(results.filter((r) => r.status === 200)).toHaveLength(9);
    expect(new Set(results.map((r) => r.body.order_id)).size).toBe(1);

    // Without a key every request creates a new order.
    const a = await placeOrder(base);
    const b = await placeOrder(base);
    expect(a).not.toBe(b);
    expect((await http_(base, 'GET', '/admin/orders')).body.orders).toHaveLength(4);
  });

  it('runs the saga to CONFIRMED and keeps terminal states', async () => {
    const { base, stub } = await setup();
    const orderId = await placeOrder(base);
    const reservationId = randomUUID();
    const steps: [string, Record<string, unknown>][] = [
      ['StockReserved', { reservation_id: reservationId, sku: 'SKU-1', quantity: 2, expires_at: new Date().toISOString() }],
      ['PaymentCaptured', { payment_id: 'cap-1', amount_minor: 1999, currency: 'EUR' }],
      ['StockCommitted', { reservation_id: reservationId }],
    ];
    for (const [type, payload] of steps) {
      const res = await http_(base, 'POST', '/events', envelope(type, orderId, payload));
      expect(res).toEqual({ status: 200, body: { status: 'applied' } });
    }
    const confirmed = await http_(base, 'GET', `/v1/orders/${orderId}`);
    expect(confirmed.body).toMatchObject({ status: 'CONFIRMED', cancel_reason: null });
    expect(await adminOrder(base, orderId)).toMatchObject({
      state: 'CONFIRMED',
      reservation_id: reservationId,
      payment_id: 'cap-1',
    });

    // Late, unmatched events are acknowledged and ignored; cancel is refused.
    const late = await http_(base, 'POST', '/events', envelope('ReservationExpired', orderId, { reservation_id: reservationId }));
    expect(late).toEqual({ status: 200, body: { status: 'ignored' } });
    const cancel = await http_(base, 'POST', `/v1/orders/${orderId}/cancel`);
    expect(cancel).toEqual({ status: 409, body: { error: 'not_cancellable' } });
    expect((await http_(base, 'GET', `/v1/orders/${orderId}`)).body.status).toBe('CONFIRMED');

    await waitFor(async () => stub.types(orderId).length === 4);
    expect(stub.types(orderId)).toEqual([
      'OrderPlaced',
      'PaymentRequested',
      'StockCommitRequested',
      'OrderConfirmed',
    ]);
    const commitReq = stub.accepted.find((e) => e.key === orderId && e.type === 'StockCommitRequested');
    expect(commitReq?.payload).toEqual({ order_id: orderId, reservation_id: reservationId });
  });

  it('customer cancel (including a bodyless JSON POST) publishes OrderCancelled once', async () => {
    const { base, stub } = await setup();
    const orderId = await placeOrder(base);
    const res = await fetch(`${base}/v1/orders/${orderId}/cancel`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
    });
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ order_id: orderId, status: 'CANCELLED' });
    expect((await http_(base, 'POST', `/v1/orders/${orderId}/cancel`)).status).toBe(409);
    expect((await http_(base, 'GET', `/v1/orders/${orderId}`)).body).toMatchObject({
      status: 'CANCELLED',
      cancel_reason: 'customer_cancelled',
    });
    // StockReserved after cancellation is ignored: no PaymentRequested.
    await http_(base, 'POST', '/events', envelope('StockReserved', orderId, { reservation_id: randomUUID() }));
    await waitFor(async () => (await http_(base, 'GET', '/admin/outbox')).body.pending === 0);
    expect(stub.types(orderId)).toEqual(['OrderPlaced', 'OrderCancelled']);
    expect(stub.accepted.find((e) => e.type === 'OrderCancelled')?.payload).toEqual({
      order_id: orderId,
      reason: 'customer_cancelled',
    });
  });

  it('consumes a duplicated event idempotently', async () => {
    const { base, svc } = await setup();
    const orderId = await placeOrder(base);
    const evt = envelope('StockReserved', orderId, { reservation_id: randomUUID() });
    expect((await http_(base, 'POST', '/events', evt)).body.status).toBe('applied');
    expect((await http_(base, 'POST', '/events', evt)).body.status).toBe('duplicate');
    // A late duplicate after a later event changes nothing either.
    await http_(base, 'POST', '/events', envelope('PaymentFailed', orderId, { reason: 'declined' }));
    expect((await http_(base, 'POST', '/events', evt)).body.status).toBe('duplicate');

    const outbox = await svc.pool.query('SELECT type FROM outbox WHERE order_id = $1 ORDER BY seq', [orderId]);
    expect(outbox.rows.map((r) => r.type)).toEqual(['OrderPlaced', 'PaymentRequested', 'OrderCancelled']);
    expect(await adminOrder(base, orderId)).toMatchObject({
      state: 'CANCELLED',
      cancel_reason: 'payment_failed',
    });
  });

  it('serializes concurrent duplicate deliveries of one event', async () => {
    const { base, svc } = await setup();
    const orderIds = await Promise.all(Array.from({ length: 5 }, () => placeOrder(base)));
    const deliveries = orderIds.flatMap((orderId) => {
      const evt = envelope('StockReserved', orderId, { reservation_id: randomUUID() });
      return Array.from({ length: 12 }, () => http_(base, 'POST', '/events', evt));
    });
    const results = await Promise.all(deliveries);
    expect(results.every((r) => r.status === 200)).toBe(true);
    expect(results.filter((r) => r.body.status === 'applied')).toHaveLength(5);
    expect(results.filter((r) => r.body.status === 'duplicate')).toHaveLength(55);
    const counts = await svc.pool.query(
      `SELECT order_id, count(*)::int AS n FROM outbox WHERE type = 'PaymentRequested' GROUP BY order_id`,
    );
    expect(counts.rows).toHaveLength(5);
    expect(counts.rows.every((r) => r.n === 1)).toBe(true);
  });

  it('serializes a customer cancel racing with saga events on one order', async () => {
    const { base, svc } = await setup();
    for (let i = 0; i < 10; i++) {
      const orderId = await placeOrder(base);
      await http_(base, 'POST', '/events', envelope('StockReserved', orderId, { reservation_id: randomUUID() }));
      const [cancel, failed, captured] = await Promise.all([
        http_(base, 'POST', `/v1/orders/${orderId}/cancel`),
        http_(base, 'POST', '/events', envelope('PaymentFailed', orderId, { reason: 'declined' })),
        http_(base, 'POST', '/events', envelope('PaymentCaptured', orderId, { payment_id: 'cap' })),
      ]);
      expect([200, 409]).toContain(cancel.status);
      expect(failed.status).toBe(200);
      expect(captured.status).toBe(200);
      const order = await adminOrder(base, orderId);
      const types = (
        await svc.pool.query('SELECT type FROM outbox WHERE order_id = $1 ORDER BY seq', [orderId])
      ).rows.map((r) => r.type);
      // Exactly one of the three inputs won from RESERVED; the others were ignored or refused.
      if (order.state === 'PAID') {
        expect(cancel.status).toBe(409);
        expect(types).toEqual(['OrderPlaced', 'PaymentRequested', 'StockCommitRequested']);
      } else {
        expect(order.state).toBe('CANCELLED');
        expect(types).toEqual(['OrderPlaced', 'PaymentRequested', 'OrderCancelled']);
        expect(cancel.status === 200).toBe(order.cancel_reason === 'customer_cancelled');
      }
    }
  });

  it('acknowledges events it does not consume and rejects non-envelopes', async () => {
    const { base } = await setup();
    const orderId = await placeOrder(base);
    expect((await http_(base, 'POST', '/events', envelope('OrderCancelled', orderId))).body.status).toBe('ignored');
    expect((await http_(base, 'POST', '/events', envelope('StockReserved', randomUUID()))).body.status).toBe('ignored');
    expect((await http_(base, 'POST', '/events', { hello: 'world' })).status).toBe(400);
  });

  it('retries publishing with backoff until event-delivery accepts', async () => {
    const { base, stub } = await setup(503);
    const orderId = await placeOrder(base);
    await waitFor(async () => stub.attempts >= 3);
    expect((await http_(base, 'GET', '/admin/outbox')).body.pending).toBe(1);
    stub.status = 202;
    await waitFor(async () => (await http_(base, 'GET', '/admin/outbox')).body.pending === 0);
    expect(stub.types(orderId)).toEqual(['OrderPlaced']);
  });

  it('drains the outbox after a restart (graceful stop)', async () => {
    const { db, stub, svc } = await setup(503);
    const ids = await Promise.all(Array.from({ length: 3 }, () => placeOrder(svc.url)));
    await svc.stop();
    stub.status = 202;
    const restarted = await startOrder(db.url, stub.url);
    await waitFor(async () => (await http_(restarted.url, 'GET', '/admin/outbox')).body.pending === 0);
    expect(stub.accepted.map((e) => e.key).sort()).toEqual([...ids].sort());
    expect((await http_(restarted.url, 'GET', '/admin/orders')).body.orders).toHaveLength(3);
  });

  it('survives SIGKILL: state and unpublished events persist and are published after restart', async () => {
    const db = await createDatabase();
    cleanups.push(db.drop);
    const stub = await new StubEventDelivery().start();
    cleanups.push(() => stub.stop());
    stub.status = 503;

    const port = 20000 + Math.floor(Math.random() * 20000);
    const base = `http://127.0.0.1:${port}`;
    const spawnService = (): ChildProcess => {
      const child = spawn(process.execPath, ['--import', 'tsx', 'src/index.ts'], {
        cwd: SERVICE_DIR,
        env: {
          ...process.env,
          PORT: String(port),
          HOST: '127.0.0.1',
          DATABASE_URL: db.url,
          EVENT_DELIVERY_URL: stub.url,
          LOG_LEVEL: 'silent',
        },
        stdio: 'ignore',
      });
      cleanups.push(async () => void child.kill('SIGKILL'));
      return child;
    };
    const healthy = () =>
      waitFor(async () => (await fetch(`${base}/healthz`).catch(() => null))?.status === 200, 20_000);

    let child = spawnService();
    await healthy();
    const orderId = await placeOrder(base);
    await http_(base, 'POST', '/events', envelope('StockReserved', orderId, { reservation_id: randomUUID() }));
    child.kill('SIGKILL');
    await new Promise((r) => child.once('exit', r));

    stub.status = 202;
    child = spawnService();
    await healthy();
    await waitFor(async () => (await http_(base, 'GET', '/admin/outbox')).body.pending === 0);
    expect(stub.types(orderId)).toEqual(['OrderPlaced', 'PaymentRequested']);
    expect((await http_(base, 'GET', `/v1/orders/${orderId}`)).body.status).toBe('PENDING');
    expect(await adminOrder(base, orderId)).toMatchObject({ state: 'RESERVED' });
    // The duplicate is still recognized after the restart.
    const dup = await http_(base, 'POST', '/events', envelope('StockReserved', orderId, { reservation_id: randomUUID() }));
    expect(dup.body.status).toBe('duplicate');

    child.kill('SIGTERM');
    const code = await new Promise((r) => child.once('exit', (c) => r(c)));
    expect(code).toBe(0);
  }, 60_000);
});
