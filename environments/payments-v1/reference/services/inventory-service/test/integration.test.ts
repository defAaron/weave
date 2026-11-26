// Integration tests against a real PostgreSQL. They run only when TEST_DATABASE_URL points to a
// role that may create databases, e.g.
//   TEST_DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres npm test -w services/inventory-service
// Each test gets a fresh database, which is dropped afterwards.

import { randomUUID } from 'node:crypto';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import pg from 'pg';
import { afterEach, describe, expect, it } from 'vitest';
import { ensureSchema } from '../src/db.js';
import { eventId, type Envelope } from '../src/outbox.js';
import type { IncomingEvent } from '../src/rules.js';
import { startService, type RunningService } from '../src/service.js';
import { InventoryStore } from '../src/store.js';

const ADMIN_URL = process.env.TEST_DATABASE_URL;

async function createDatabase(): Promise<{ url: string; drop: () => Promise<void> }> {
  const name = `inv_test_${randomUUID().replace(/-/g, '')}`;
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
}

function ev(type: string, orderId: string, payload: Record<string, unknown> = {}): IncomingEvent {
  return { event_id: eventId(type, orderId), type, order_id: orderId, payload: { ...payload, order_id: orderId } };
}

async function outboxTypes(pool: pg.Pool, orderId: string): Promise<string[]> {
  const r = await pool.query('SELECT type FROM outbox WHERE order_id = $1 ORDER BY seq', [orderId]);
  return r.rows.map((x) => x.type as string);
}

async function stockOf(pool: pg.Pool, sku: string) {
  const r = await pool.query('SELECT available, reserved, sold FROM stock WHERE sku = $1', [sku]);
  return r.rows[0] as { available: number; reserved: number; sold: number };
}

const cleanups: (() => Promise<void>)[] = [];
afterEach(async () => {
  while (cleanups.length) await cleanups.pop()!();
});

async function freshStore(ttlMs: number): Promise<{ pool: pg.Pool; store: InventoryStore }> {
  const db = await createDatabase();
  const pool = new pg.Pool({ connectionString: db.url, max: 30 });
  cleanups.push(db.drop, () => pool.end());
  await ensureSchema(pool);
  await ensureSchema(pool); // idempotent (REQ-GEN-2)
  return { pool, store: new InventoryStore(pool, ttlMs) };
}

describe.skipIf(!ADMIN_URL)('inventory-service with PostgreSQL', () => {
  it('never oversells under concurrent orders (REQ-INV-2)', async () => {
    const { pool, store } = await freshStore(60_000);
    await store.setStock('SKU-A', 7);
    const orders = Array.from({ length: 40 }, (_, i) => ({ id: randomUUID(), q: 1 + (i % 3) }));
    await Promise.all(orders.map((o) => store.handle(ev('OrderPlaced', o.id, { sku: 'SKU-A', quantity: o.q }))));
    const s = await stockOf(pool, 'SKU-A');
    expect(s.available).toBeGreaterThanOrEqual(0);
    expect(s.available + s.reserved + s.sold).toBe(7);
    let reservedQty = 0;
    for (const o of orders) {
      const types = await outboxTypes(pool, o.id);
      expect(types.length).toBe(1);
      if (types[0] === 'StockReserved') reservedQty += o.q;
      else expect(types[0]).toBe('StockRejected');
    }
    expect(reservedQty).toBe(s.reserved);
    expect(s.reserved).toBeGreaterThanOrEqual(5); // 7 units, quantities 1..3: at least 5 fit
  });

  it('duplicate OrderPlaced creates one reservation (REQ-INV-3)', async () => {
    const { pool, store } = await freshStore(60_000);
    await store.setStock('SKU-B', 10);
    const id = randomUUID();
    const e = ev('OrderPlaced', id, { sku: 'SKU-B', quantity: 3 });
    await Promise.all(Array.from({ length: 10 }, () => store.handle(e)));
    expect(await stockOf(pool, 'SKU-B')).toEqual({ available: 7, reserved: 3, sold: 0 });
    expect(await outboxTypes(pool, id)).toEqual(['StockReserved']);
  });

  it('rejects unknown SKUs and insufficient stock with the right reason', async () => {
    const { pool, store } = await freshStore(60_000);
    await store.setStock('SKU-C', 1);
    const a = randomUUID();
    const b = randomUUID();
    await store.handle(ev('OrderPlaced', a, { sku: 'NOPE', quantity: 1 }));
    await store.handle(ev('OrderPlaced', b, { sku: 'SKU-C', quantity: 2 }));
    const r = await pool.query(`SELECT order_id, envelope FROM outbox WHERE type = 'StockRejected'`);
    const reasons = Object.fromEntries(r.rows.map((x) => [x.order_id, x.envelope.payload.reason]));
    expect(reasons).toEqual({ [a]: 'unknown_sku', [b]: 'insufficient_stock' });
  });

  it('commit and expiry are mutually exclusive (REQ-INV-4, REQ-INV-5)', async () => {
    const { pool, store } = await freshStore(40);
    await store.setStock('SKU-D', 100);
    const ids = Array.from({ length: 40 }, () => randomUUID());
    for (const id of ids) await store.handle(ev('OrderPlaced', id, { sku: 'SKU-D', quantity: 1 }));
    await new Promise((r) => setTimeout(r, 30));
    await Promise.all([
      ...ids.map((id) => store.handle(ev('StockCommitRequested', id))),
      store.expireDue(), store.expireDue(), store.expireDue(),
      ...ids.map((id) => store.handle(ev('StockCommitRequested', id))),
    ]);
    await new Promise((r) => setTimeout(r, 60));
    await store.expireDue();
    let committed = 0;
    for (const id of ids) {
      const types = await outboxTypes(pool, id);
      const state = (await pool.query('SELECT state FROM reservations WHERE order_id = $1', [id])).rows[0].state;
      if (state === 'committed') {
        committed++;
        expect(types).toEqual(['StockReserved', 'StockCommitted']);
      } else {
        expect(state).toBe('expired');
        expect(types.filter((t) => t === 'ReservationExpired')).toHaveLength(1);
        expect(types).toContain('StockCommitFailed');
        expect(types).not.toContain('StockCommitted');
      }
    }
    expect(await stockOf(pool, 'SKU-D')).toEqual({ available: 100 - committed, reserved: 0, sold: committed });
  });

  it('releases on cancel, keeps committed, and tombstones cancel-before-place (REQ-INV-6)', async () => {
    const { pool, store } = await freshStore(60_000);
    await store.setStock('SKU-E', 5);
    const a = randomUUID();
    const b = randomUUID();
    const c = randomUUID();
    await store.handle(ev('OrderPlaced', a, { sku: 'SKU-E', quantity: 2 }));
    await store.handle(ev('OrderCancelled', a, { reason: 'customer_cancelled' }));
    await store.handle(ev('OrderCancelled', a, { reason: 'customer_cancelled' }));
    expect(await stockOf(pool, 'SKU-E')).toEqual({ available: 5, reserved: 0, sold: 0 });
    await store.handle(ev('StockCommitRequested', a));
    expect(await outboxTypes(pool, a)).toEqual(['StockReserved', 'StockCommitFailed']);
    const failed = await pool.query(`SELECT envelope FROM outbox WHERE order_id = $1 AND type = 'StockCommitFailed'`, [a]);
    expect(failed.rows[0].envelope.payload.reason).toBe('reservation_released');

    await store.handle(ev('OrderPlaced', b, { sku: 'SKU-E', quantity: 1 }));
    await store.handle(ev('StockCommitRequested', b));
    await store.handle(ev('OrderCancelled', b, { reason: 'payment_failed' }));
    expect(await stockOf(pool, 'SKU-E')).toEqual({ available: 4, reserved: 0, sold: 1 });

    await store.handle(ev('OrderCancelled', c, { reason: 'customer_cancelled' }));
    await store.handle(ev('OrderPlaced', c, { sku: 'SKU-E', quantity: 1 }));
    expect(await stockOf(pool, 'SKU-E')).toEqual({ available: 4, reserved: 0, sold: 1 });
    expect(await outboxTypes(pool, c)).toEqual([]);
  });

  it('an admin stock reset detaches active reservations instead of corrupting the counts', async () => {
    const { pool, store } = await freshStore(50);
    await store.setStock('SKU-G', 4);
    const a = randomUUID();
    await store.handle(ev('OrderPlaced', a, { sku: 'SKU-G', quantity: 3 }));
    await store.setStock('SKU-G', 2);
    await new Promise((r) => setTimeout(r, 80));
    await store.handle(ev('OrderPlaced', randomUUID(), { sku: 'SKU-G', quantity: 1 }));
    await new Promise((r) => setTimeout(r, 80));
    expect(await store.expireDue()).toBe(1); // only the reservation made after the reset
    expect(await stockOf(pool, 'SKU-G')).toEqual({ available: 2, reserved: 0, sold: 0 });
  });

  it('expires reservations after a restart and publishes through the outbox (REQ-GEN-5)', async () => {
    const db = await createDatabase();
    cleanups.push(db.drop);
    const ed = await new StubEventDelivery().start();
    cleanups.push(() => ed.stop());
    const cfg = { port: 0, databaseUrl: db.url, eventDeliveryUrl: ed.url, reservationTtlMs: 600 };
    let svc: RunningService = await startService(cfg, { logLevel: false, host: '127.0.0.1' });
    await svc.ready;
    const post = (path: string, body: unknown) =>
      fetch(`${svc.url}${path}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
    expect((await post('/admin/stock', { sku: 'SKU-F', quantity: 3 })).status).toBe(200);
    const id = randomUUID();
    const env = { event_id: eventId('OrderPlaced', id), type: 'OrderPlaced', key: id, producer: 'order-service',
      occurred_at: new Date().toISOString(), payload: { order_id: id, sku: 'SKU-F', quantity: 2, amount_minor: 5, currency: 'EUR' }, extra: true };
    expect((await post('/events', env)).status).toBe(200);
    await svc.stop();
    await new Promise((r) => setTimeout(r, 900));
    svc = await startService(cfg, { logLevel: false, host: '127.0.0.1' });
    cleanups.push(() => svc.stop());
    await svc.ready;
    const deadline = Date.now() + 2000;
    let stock: unknown;
    while (Date.now() < deadline) {
      stock = await (await fetch(`${svc.url}/stock/SKU-F`)).json();
      if ((stock as { reserved: number }).reserved === 0) break;
      await new Promise((r) => setTimeout(r, 50));
    }
    expect(stock).toEqual({ sku: 'SKU-F', available: 3, reserved: 0, sold: 0 });
    const until = Date.now() + 2000;
    while (ed.accepted.length < 2 && Date.now() < until) await new Promise((r) => setTimeout(r, 50));
    expect(ed.accepted.map((e) => e.type)).toEqual(['StockReserved', 'ReservationExpired']);
    expect(ed.accepted[0]).toMatchObject({ key: id, producer: 'inventory-service', event_id: eventId('StockReserved', id) });
    expect((await fetch(`${svc.url}/stock/NOPE`)).status).toBe(404);
  });
});
