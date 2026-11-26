// Integration tests against a real PostgreSQL and the environment's fake-gateway (run in-process).
// They run only when TEST_DATABASE_URL points to a role that may create databases, e.g.
//   TEST_DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres npm test -w services/payment-service
// The SIGKILL test also needs the built service (npm run build).

import { spawn, type ChildProcess } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { fileURLToPath } from 'node:url';
import pg from 'pg';
import { afterEach, describe, expect, it } from 'vitest';
// The environment's gateway fake, imported from the repository (tests only).
import { buildApp as buildGateway } from '../../../platform/fake-gateway/src/app.js';
import type { Config } from '../src/config.js';
import { eventId, type Envelope } from '../src/outbox.js';
import { startService, type RunningService } from '../src/service.js';

const ADMIN_URL = process.env.TEST_DATABASE_URL;
const SERVICE_DIR = fileURLToPath(new URL('..', import.meta.url));

async function createDatabase(): Promise<{ url: string; drop: () => Promise<void> }> {
  const name = `pay_test_${randomUUID().replace(/-/g, '')}`;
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

class StubEventDelivery {
  readonly accepted: Envelope[] = [];
  url = '';
  private server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      const env = JSON.parse(body) as Envelope;
      if (!this.accepted.some((e) => e.event_id === env.event_id)) this.accepted.push(env);
      res.writeHead(202, { 'content-type': 'application/json' });
      res.end('{}');
    });
  });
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

interface Env {
  db: string;
  gatewayUrl: string;
  gateway: ReturnType<typeof buildGateway>;
  ed: StubEventDelivery;
}

const cleanups: (() => Promise<unknown>)[] = [];
afterEach(async () => {
  while (cleanups.length) await cleanups.pop()!();
});

async function environment(): Promise<Env> {
  const db = await createDatabase();
  cleanups.push(db.drop);
  const gateway = buildGateway();
  await gateway.listen({ port: 0, host: '127.0.0.1' });
  cleanups.push(() => gateway.close());
  const gatewayUrl = `http://127.0.0.1:${(gateway.server.address() as AddressInfo).port}`;
  const ed = await new StubEventDelivery().start();
  cleanups.push(() => ed.stop());
  return { db: db.url, gatewayUrl, gateway, ed };
}

function config(env: Env, over: Partial<Config> = {}): Config {
  return {
    port: 0, databaseUrl: env.db, eventDeliveryUrl: env.ed.url, gatewayUrl: env.gatewayUrl,
    gatewayTimeoutMs: 300, paymentDeadlineMs: 5000, ...over,
  };
}

async function service(env: Env, over: Partial<Config> = {}): Promise<RunningService> {
  const svc = await startService(config(env, over), { logLevel: false, host: '127.0.0.1' });
  cleanups.push(() => svc.stop());
  await svc.ready;
  return svc;
}

function envelope(type: string, orderId: string, payload: Record<string, unknown>) {
  return { event_id: eventId(type, orderId), type, key: orderId, producer: 'order-service',
    occurred_at: new Date().toISOString(), payload: { ...payload, order_id: orderId } };
}

async function deliver(url: string, body: unknown): Promise<number> {
  const res = await fetch(`${url}/events`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  await res.text();
  return res.status;
}

async function faults(env: Env, f: Record<string, unknown>) {
  await fetch(`${env.gatewayUrl}/admin/faults`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(f) });
}

async function ledger(env: Env, orderId: string): Promise<{ kind: string; capture_id: string | null; idempotency_key: string }[]> {
  const body = (await (await fetch(`${env.gatewayUrl}/admin/ledger`)).json()) as { entries: { order_id: string; kind: string; capture_id: string | null; idempotency_key: string }[] };
  return body.entries.filter((e) => e.order_id === orderId);
}

async function until<T>(fn: () => Promise<T>, ok: (v: T) => boolean, ms = 10_000): Promise<T> {
  const end = Date.now() + ms;
  for (;;) {
    let v: T | undefined;
    try {
      v = await fn();
      if (ok(v)) return v;
    } catch {
      // not up yet
    }
    if (Date.now() > end) throw new Error(`timeout; last ${JSON.stringify(v)}`);
    await new Promise((r) => setTimeout(r, 50));
  }
}

async function payment(url: string, orderId: string): Promise<{ status: number; body: Record<string, unknown> }> {
  const res = await fetch(`${url}/payments/${orderId}`);
  return { status: res.status, body: (await res.json()) as Record<string, unknown> };
}

describe.skipIf(!ADMIN_URL)('payment-service with PostgreSQL and fake-gateway', () => {
  it('captures exactly once under timeouts after success and 5xx (REQ-PAY-1/2/3)', async () => {
    const env = await environment();
    const svc = await service(env);
    await faults(env, { seed: 1, timeout_after_success_rate: 1, fail_before_rate: 0.3, hang_ms: 3000 });
    const id = randomUUID();
    const pr = envelope('PaymentRequested', id, { amount_minor: 1999, currency: 'EUR' });
    await Promise.all([deliver(svc.url, pr), deliver(svc.url, pr), deliver(svc.url, pr)]);
    const p = await until(() => payment(svc.url, id), (r) => r.body.status === 'captured');
    const entries = await ledger(env, id);
    expect(entries.map((e) => e.kind)).toEqual(['authorize', 'capture']);
    expect(p.body).toEqual({ order_id: id, status: 'captured', payment_id: entries[1].capture_id, amount_minor: 1999, currency: 'EUR' });
    await until(async () => env.ed.types(id), (t) => t.length === 1);
    const ev = env.ed.accepted.find((e) => e.key === id)!;
    expect(ev).toMatchObject({ type: 'PaymentCaptured', producer: 'payment-service', event_id: eventId('PaymentCaptured', id),
      payload: { order_id: id, payment_id: entries[1].capture_id, amount_minor: 1999, currency: 'EUR' } });
  });

  it('publishes PaymentFailed(declined) on 402 (REQ-PAY-4)', async () => {
    const env = await environment();
    const svc = await service(env);
    await faults(env, { decline_amounts: [777] });
    const id = randomUUID();
    expect(await deliver(svc.url, envelope('PaymentRequested', id, { amount_minor: 777, currency: 'EUR' }))).toBe(200);
    await until(() => payment(svc.url, id), (r) => r.body.status === 'failed');
    await until(async () => env.ed.accepted.filter((e) => e.key === id), (a) => a.length === 1);
    expect(env.ed.accepted.find((e) => e.key === id)!.payload).toEqual({ order_id: id, reason: 'declined' });
    expect(await ledger(env, id)).toEqual([]);
  });

  it('fails at the deadline when no capture started, then voids (REQ-PAY-5)', async () => {
    const env = await environment();
    const svc = await service(env, { paymentDeadlineMs: 300, gatewayTimeoutMs: 800 });
    await faults(env, { timeout_after_success_rate: 1, hang_ms: 5000 });
    const id = randomUUID();
    const t0 = Date.now();
    await deliver(svc.url, envelope('PaymentRequested', id, { amount_minor: 500, currency: 'EUR' }));
    await until(async () => env.ed.types(id), (t) => t.length === 1);
    expect(Date.now() - t0).toBeLessThan(700); // published at the deadline, not after the hung call
    expect(env.ed.accepted.find((e) => e.key === id)!.payload).toEqual({ order_id: id, reason: 'deadline_exceeded' });
    await until(() => ledger(env, id), (l) => l.length === 2);
    expect((await ledger(env, id)).map((e) => e.kind)).toEqual(['authorize', 'void']);
    expect((await payment(svc.url, id)).body.status).toBe('failed');
  });

  it('never authorizes after OrderCancelled arrived first (REQ-PAY-7)', async () => {
    const env = await environment();
    const svc = await service(env);
    const id = randomUUID();
    await deliver(svc.url, envelope('OrderCancelled', id, { reason: 'customer_cancelled' }));
    expect((await payment(svc.url, id)).status).toBe(404);
    await deliver(svc.url, envelope('PaymentRequested', id, { amount_minor: 500, currency: 'EUR' }));
    await new Promise((r) => setTimeout(r, 500));
    expect(await ledger(env, id)).toEqual([]);
    expect((await payment(svc.url, id)).body).toMatchObject({ status: 'voided', payment_id: null });
    expect(env.ed.types(id)).toEqual([]);
  });

  it('voids an authorization or refunds a capture exactly once on cancellation (REQ-PAY-7)', async () => {
    const env = await environment();
    const svc = await service(env);
    // Cancelled after capture: one refund despite duplicate cancellations.
    const a = randomUUID();
    await deliver(svc.url, envelope('PaymentRequested', a, { amount_minor: 100, currency: 'EUR' }));
    await until(() => payment(svc.url, a), (r) => r.body.status === 'captured');
    const cancelA = envelope('OrderCancelled', a, { reason: 'reservation_expired' });
    await Promise.all([deliver(svc.url, cancelA), deliver(svc.url, cancelA), deliver(svc.url, cancelA)]);
    await until(() => payment(svc.url, a), (r) => r.body.status === 'refunded');
    expect((await ledger(env, a)).map((e) => e.kind)).toEqual(['authorize', 'capture', 'refund']);

    // Cancelled while the capture is in flight (its response held): refund after it succeeds.
    await faults(env, { timeout_after_success_rate: 1, hang_ms: 5000 });
    const b = randomUUID();
    await deliver(svc.url, envelope('PaymentRequested', b, { amount_minor: 200, currency: 'EUR' }));
    await until(() => ledger(env, b), (l) => l.some((e) => e.kind === 'capture'));
    await deliver(svc.url, envelope('OrderCancelled', b, { reason: 'customer_cancelled' }));
    await faults(env, {});
    await until(() => payment(svc.url, b), (r) => r.body.status === 'refunded');
    expect((await ledger(env, b)).map((e) => e.kind)).toEqual(['authorize', 'capture', 'refund']);
  });

  it('resumes after SIGKILL during a held capture without a second charge (REQ-GEN-5)', async () => {
    if (!existsSync(`${SERVICE_DIR}/dist/index.js`)) return; // needs npm run build
    const env = await environment();
    const port = 20000 + Math.floor(Math.random() * 20000);
    const spawnSvc = (): ChildProcess =>
      spawn(process.execPath, ['dist/index.js'], {
        cwd: SERVICE_DIR,
        env: { ...process.env, PORT: String(port), DATABASE_URL: env.db, EVENT_DELIVERY_URL: env.ed.url,
          GATEWAY_URL: env.gatewayUrl, GATEWAY_TIMEOUT_MS: '10000', PAYMENT_DEADLINE_MS: '20000' },
        stdio: 'ignore',
      });
    let child = spawnSvc();
    cleanups.push(async () => child.kill('SIGKILL'));
    const url = `http://127.0.0.1:${port}`;
    await until(() => fetch(`${url}/healthz`).then((r) => r.status), (s) => s === 200);
    await faults(env, { timeout_after_success_rate: 1, hang_ms: 30_000 });
    const id = randomUUID();
    await deliver(url, envelope('PaymentRequested', id, { amount_minor: 4242, currency: 'USD' }));
    await until(() => ledger(env, id), (l) => l.some((e) => e.kind === 'capture'), 20_000);
    child.kill('SIGKILL');
    await new Promise((r) => child.once('exit', r));
    await faults(env, {});
    child = spawnSvc();
    await until(() => payment(url, id), (r) => r.body.status === 'captured', 20_000);
    await until(async () => env.ed.types(id), (t) => t.length === 1);
    const entries = await ledger(env, id);
    expect(entries.map((e) => e.kind)).toEqual(['authorize', 'capture']);
    expect(env.ed.accepted.find((e) => e.key === id)!.payload.payment_id).toBe(entries[1].capture_id);
  }, 60_000);
});
