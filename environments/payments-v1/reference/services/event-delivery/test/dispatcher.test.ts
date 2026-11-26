// Dispatcher logic against an in-memory store and a scripted transport.

import { describe, expect, it } from 'vitest';
import { Dispatcher, Limiter } from '../src/dispatcher.js';
import type { DeliveryStore, PendingDelivery } from '../src/store.js';

class MemoryStore {
  seq = 0;
  rows: { subscriber: string; key: string; seq: number; type: string; acked: boolean }[] = [];
  add(subscriber: string, key: string, type: string) {
    this.rows.push({ subscriber, key, seq: ++this.seq, type, acked: false });
  }
  async laneHead(subscriber: string, key: string): Promise<PendingDelivery | null> {
    const r = this.rows.filter((x) => x.subscriber === subscriber && x.key === key && !x.acked).sort((a, b) => a.seq - b.seq)[0];
    if (!r) return null;
    return {
      subscriber,
      key,
      eventSeq: String(r.seq),
      envelope: { event_id: `e${r.seq}`, type: r.type, key, producer: 'p', occurred_at: '', payload: {} },
    };
  }
  async pendingLanes() {
    const seen = new Map<string, { subscriber: string; key: string }>();
    for (const r of this.rows) if (!r.acked) seen.set(`${r.subscriber}|${r.key}`, { subscriber: r.subscriber, key: r.key });
    return [...seen.values()];
  }
  async markAcked(subscriber: string, eventSeq: string) {
    const r = this.rows.find((x) => x.subscriber === subscriber && String(x.seq) === eventSeq);
    if (r) r.acked = true;
  }
  pending() {
    return this.rows.filter((r) => !r.acked).length;
  }
}

const silent = { info() {}, warn() {}, error() {} };

async function until(cond: () => boolean, ms = 5000) {
  const end = Date.now() + ms;
  while (!cond()) {
    if (Date.now() > end) throw new Error('timeout');
    await new Promise((r) => setTimeout(r, 5));
  }
}

describe('Dispatcher', () => {
  it('delivers in per-key order, retrying failures until acknowledged', async () => {
    const store = new MemoryStore();
    const log: string[] = [];
    let n = 0;
    const fetchImpl = (async (url: string, init: RequestInit) => {
      const env = JSON.parse(String(init.body));
      log.push(`${env.key}:${env.event_id}`);
      n++;
      // Fail every other attempt (like a dropped ack).
      return new Response('{}', { status: n % 2 === 0 ? 504 : 200 });
    }) as unknown as typeof fetch;
    const d = new Dispatcher(store as unknown as DeliveryStore, { transportUrl: 'http://t', logger: silent, fetchImpl, scanIntervalMs: 20 });
    for (let i = 0; i < 5; i++) store.add('order-service', 'k1', 'StockReserved');
    for (let i = 0; i < 5; i++) store.add('order-service', 'k2', 'StockReserved');
    d.start();
    await until(() => store.pending() === 0);
    await d.stop();
    for (const k of ['k1', 'k2']) {
      const ids = log.filter((l) => l.startsWith(`${k}:`)).map((l) => Number(l.split(':e')[1]));
      expect(ids).toEqual([...ids].sort((a, b) => a - b));
      expect(new Set(ids).size).toBe(5);
    }
  });

  it('a failing key or subscriber does not block other lanes (REQ-DEL-5)', async () => {
    const store = new MemoryStore();
    const delivered: string[] = [];
    const fetchImpl = (async (url: string, init: RequestInit) => {
      const env = JSON.parse(String(init.body));
      if (env.key === 'bad' || url.endsWith('/payment-service')) return new Response('', { status: 500 });
      delivered.push(`${url.split('/').pop()}:${env.key}`);
      return new Response('{}', { status: 200 });
    }) as unknown as typeof fetch;
    const d = new Dispatcher(store as unknown as DeliveryStore, { transportUrl: 'http://t', logger: silent, fetchImpl, scanIntervalMs: 20 });
    store.add('order-service', 'bad', 'StockReserved');
    store.add('order-service', 'bad', 'StockCommitted');
    store.add('payment-service', 'good', 'OrderCancelled');
    store.add('inventory-service', 'good', 'OrderCancelled');
    store.add('order-service', 'good', 'StockReserved');
    d.start();
    await until(() => delivered.length === 2);
    expect(delivered.sort()).toEqual(['inventory-service:good', 'order-service:good']);
    expect(store.pending()).toBe(3);
    await d.stop();
  });

  it('notify starts a lane immediately and a lane re-checks after a concurrent notify', async () => {
    const store = new MemoryStore();
    const fetchImpl = (async () => new Response('{}', { status: 200 })) as unknown as typeof fetch;
    const d = new Dispatcher(store as unknown as DeliveryStore, {
      transportUrl: 'http://t', logger: silent, fetchImpl, scanIntervalMs: 60_000,
    });
    d.start();
    await new Promise((r) => setTimeout(r, 20));
    for (let i = 0; i < 50; i++) {
      store.add('order-service', 'k', 'StockReserved');
      d.notify('order-service', 'k');
      if (i % 7 === 0) await new Promise((r) => setTimeout(r, 1));
    }
    await until(() => store.pending() === 0, 2000);
    await d.stop();
  });
});

describe('Limiter', () => {
  it('admits at most max holders in FIFO order', async () => {
    const l = new Limiter(2);
    await l.acquire();
    await l.acquire();
    const order: number[] = [];
    const p1 = l.acquire().then(() => order.push(1));
    const p2 = l.acquire().then(() => order.push(2));
    expect(l.queued).toBe(2);
    l.release();
    l.release();
    await Promise.all([p1, p2]);
    expect(order).toEqual([1, 2]);
    expect(l.inUse).toBe(2);
  });
});
