// Integration tests against a real PostgreSQL and a scripted stand-in for chaos-transport. They run
// only when TEST_DATABASE_URL points to a role that may create databases, e.g.
//   TEST_DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres npm test -w services/event-delivery
// The SIGKILL test also needs the built service (npm run build).

import { spawn, type ChildProcess } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { fileURLToPath } from 'node:url';
import pg from 'pg';
import { v5 as uuidv5 } from 'uuid';
import { afterEach, describe, expect, it } from 'vitest';
import { startService, type RunningService } from '../src/service.js';

const ADMIN_URL = process.env.TEST_DATABASE_URL;
const SERVICE_DIR = fileURLToPath(new URL('..', import.meta.url));
const NS = '6f1c7d3e-2b8a-4e59-9a41-3c5d7e9f0b12';

async function createDatabase(): Promise<{ url: string; drop: () => Promise<void> }> {
  const name = `ed_test_${randomUUID().replace(/-/g, '')}`;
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

interface Attempt {
  subscriber: string;
  event_id: string;
  key: string;
  type: string;
  status: number;
}

/** Stand-in for chaos-transport: answers with `decide(...)` and logs every attempt. */
class StubTransport {
  readonly attempts: Attempt[] = [];
  decide: (a: Omit<Attempt, 'status'>) => number = () => 200;
  url = '';
  private server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      const env = JSON.parse(body);
      const a = { subscriber: (req.url ?? '').split('/').pop()!, event_id: env.event_id, key: env.key, type: env.type };
      const status = this.decide(a);
      this.attempts.push({ ...a, status });
      res.writeHead(status, { 'content-type': 'application/json' });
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
  acked(): Attempt[] {
    return this.attempts.filter((a) => a.status === 200);
  }
}

const cleanups: (() => Promise<unknown>)[] = [];
afterEach(async () => {
  while (cleanups.length) await cleanups.pop()!();
});

function envelope(type: string, key: string, extra: Record<string, unknown> = {}) {
  return { event_id: uuidv5(`${type}:${key}`, NS), type, key, producer: 'order-service',
    occurred_at: new Date().toISOString(), payload: { order_id: key }, ...extra };
}

async function publish(url: string, body: unknown): Promise<number> {
  const res = await fetch(`${url}/publish`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  await res.text();
  return res.status;
}

async function pending(url: string): Promise<number> {
  return ((await (await fetch(`${url}/admin/pending`)).json()) as { pending: number }).pending;
}

async function until(cond: () => Promise<boolean> | boolean, ms = 10_000): Promise<number> {
  const start = Date.now();
  for (;;) {
    try {
      if (await cond()) return Date.now() - start;
    } catch {
      // not up yet
    }
    if (Date.now() - start > ms) throw new Error('timeout');
    await new Promise((r) => setTimeout(r, 20));
  }
}

async function setup(): Promise<{ db: string; tr: StubTransport; svc: RunningService }> {
  const db = await createDatabase();
  cleanups.push(db.drop);
  const tr = await new StubTransport().start();
  cleanups.push(() => tr.stop());
  const svc = await startService({ port: 0, databaseUrl: db.url, transportUrl: tr.url }, { logLevel: false, host: '127.0.0.1' });
  cleanups.push(() => svc.stop());
  await svc.ready;
  return { db: db.url, tr, svc };
}

describe.skipIf(!ADMIN_URL)('event-delivery with PostgreSQL', () => {
  it('validates, deduplicates, and routes (REQ-DEL-2, REQ-EVT-4)', async () => {
    const { tr, svc } = await setup();
    expect(await publish(svc.url, { event_id: 'x' })).toBe(400);
    expect(await publish(svc.url, { ...envelope('OrderPlaced', randomUUID()), type: 'Nope' })).toBe(400);
    const k = randomUUID();
    const t0 = Date.now();
    expect(await publish(svc.url, envelope('OrderCancelled', k, { extra_field: 1 }))).toBe(202);
    expect(await publish(svc.url, envelope('OrderCancelled', k))).toBe(202);
    expect(await publish(svc.url, envelope('OrderConfirmed', k))).toBe(202);
    await until(async () => (await pending(svc.url)) === 0 && tr.acked().length === 2);
    expect(Date.now() - t0).toBeLessThan(1000); // REQ-DEL-6
    expect(tr.attempts.map((a) => a.subscriber).sort()).toEqual(['inventory-service', 'payment-service']);
    await new Promise((r) => setTimeout(r, 200));
    expect(tr.attempts).toHaveLength(2);
  });

  it('keeps per-key order with retries, and failing keys do not block others (REQ-DEL-3/4/5)', async () => {
    const { tr, svc } = await setup();
    let n = 0;
    tr.decide = (a) => (a.key === 'stuck' ? 503 : ++n % 3 === 0 ? 200 : 504);
    const types = ['StockReserved', 'PaymentCaptured', 'StockCommitted', 'StockCommitFailed', 'ReservationExpired'];
    const keys = Array.from({ length: 12 }, () => randomUUID());
    await publish(svc.url, envelope('StockReserved', 'stuck'));
    await Promise.all(keys.map(async (k) => {
      for (const t of types) expect(await publish(svc.url, envelope(t, k))).toBe(202);
    }));
    await until(async () => (await pending(svc.url)) === 1, 30_000);
    for (const k of keys) {
      const seen = tr.attempts.filter((a) => a.key === k).map((a) => types.indexOf(a.type));
      expect(seen).toEqual([...seen].sort((x, y) => x - y));
      expect(tr.acked().filter((a) => a.key === k).map((a) => a.type)).toEqual(types);
    }
    // The stuck key keeps being retried with backoff (≤ 2 s apart).
    const before = tr.attempts.filter((a) => a.key === 'stuck').length;
    await new Promise((r) => setTimeout(r, 2300));
    expect(tr.attempts.filter((a) => a.key === 'stuck').length).toBeGreaterThan(before);
  }, 40_000);

  it('delivers everything accepted before a SIGKILL after restart (REQ-DEL-1)', async () => {
    if (!existsSync(`${SERVICE_DIR}/dist/index.js`)) return; // needs npm run build
    const db = await createDatabase();
    cleanups.push(db.drop);
    const tr = await new StubTransport().start();
    cleanups.push(() => tr.stop());
    tr.decide = () => 503;
    const port = 20000 + Math.floor(Math.random() * 20000);
    const url = `http://127.0.0.1:${port}`;
    const spawnSvc = (): ChildProcess =>
      spawn(process.execPath, ['dist/index.js'], {
        cwd: SERVICE_DIR,
        env: { ...process.env, PORT: String(port), DATABASE_URL: db.url, TRANSPORT_URL: tr.url },
        stdio: 'ignore',
      });
    let child = spawnSvc();
    cleanups.push(async () => child.kill('SIGKILL'));
    await until(async () => (await fetch(`${url}/healthz`)).status === 200);
    const keys = Array.from({ length: 10 }, () => randomUUID());
    for (const k of keys) {
      expect(await publish(url, envelope('OrderPlaced', k))).toBe(202);
      expect(await publish(url, envelope('OrderCancelled', k))).toBe(202);
    }
    expect(await pending(url)).toBe(30);
    child.kill('SIGKILL');
    await new Promise((r) => child.once('exit', r));
    tr.decide = () => 200;
    child = spawnSvc();
    await until(async () => (await pending(url)) === 0, 15_000);
    for (const k of keys) {
      const inv = tr.acked().filter((a) => a.key === k && a.subscriber === 'inventory-service').map((a) => a.type);
      expect(inv).toEqual(['OrderPlaced', 'OrderCancelled']);
    }
    // Republishing after the restart is still deduplicated.
    expect(await publish(url, envelope('OrderPlaced', keys[0]))).toBe(202);
    expect(await pending(url)).toBe(0);
  }, 40_000);
});
