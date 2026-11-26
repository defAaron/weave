// Unit tests for alt-a event-delivery: envelope checks, routing, backoff bounds, scheduler order.

import { describe, expect, it } from 'vitest';
import { retryDelayMs } from '../src/backoff.js';
import { checkEnvelope, subscribersOf } from '../src/envelope.js';
import { Scheduler } from '../src/scheduler.js';
import type { Delivery } from '../src/store.js';

const silent = { info() {}, warn() {} };

function env(type: string, key: string, n: number) {
  return {
    event_id: `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`,
    type,
    key,
    producer: 'order-service',
    occurred_at: '2026-11-25T12:00:00.000Z',
    payload: { order_id: key },
  };
}

async function until(cond: () => boolean, ms = 5000) {
  const end = Date.now() + ms;
  while (!cond()) {
    if (Date.now() > end) throw new Error('timeout');
    await new Promise((r) => setTimeout(r, 5));
  }
}

describe('envelope', () => {
  it('routes exactly per §3.2', () => {
    expect(subscribersOf('OrderPlaced')).toEqual(['inventory-service']);
    expect(subscribersOf('OrderCancelled')).toEqual(['inventory-service', 'payment-service']);
    expect(subscribersOf('PaymentRequested')).toEqual(['payment-service']);
    expect(subscribersOf('StockCommitFailed')).toEqual(['order-service']);
    expect(subscribersOf('OrderConfirmed')).toEqual([]);
  });

  it('accepts valid envelopes with extra fields and rejects invalid ones', () => {
    expect(typeof checkEnvelope({ ...env('OrderPlaced', 'k', 1), extra: 1 })).toBe('object');
    expect(typeof checkEnvelope({ ...env('Nope', 'k', 1) })).toBe('string');
    expect(typeof checkEnvelope({ ...env('OrderPlaced', 'k', 1), event_id: 'x' })).toBe('string');
    expect(typeof checkEnvelope({ ...env('OrderPlaced', 'k', 1), payload: [] })).toBe('string');
    const { key: _k, ...noKey } = env('OrderPlaced', 'k', 1);
    expect(typeof checkEnvelope(noKey)).toBe('string');
    expect(typeof checkEnvelope('x')).toBe('string');
  });
});

describe('backoff', () => {
  it('starts at most 200 ms and never exceeds 2 s', () => {
    expect(retryDelayMs(1, () => 0)).toBeLessThanOrEqual(200);
    for (let f = 1; f < 100; f++) {
      expect(retryDelayMs(f, () => 0)).toBeLessThanOrEqual(2000);
      expect(retryDelayMs(f, () => 0.999)).toBeGreaterThan(0);
    }
    expect(retryDelayMs(50, () => 0)).toBe(1500);
  });
});

describe('Scheduler', () => {
  it('delivers each lane in position order, retrying until acknowledged', async () => {
    const acked: number[] = [];
    const sent: string[] = [];
    let n = 0;
    const fetchImpl = (async (_url: string, init: RequestInit) => {
      const e = JSON.parse(String(init.body));
      sent.push(`${e.key}:${e.event_id.slice(-2)}`);
      n++;
      return new Response('{}', { status: n % 3 === 0 ? 504 : 200 });
    }) as unknown as typeof fetch;
    const s = new Scheduler(
      { ack: async (_s, p) => void acked.push(p) },
      { transportUrl: 'http://t', logger: silent, fetchImpl, delay: () => 1 },
    );
    const ds: Delivery[] = [];
    for (let i = 1; i <= 6; i++) {
      const key = i % 2 === 0 ? 'a' : 'b';
      ds.push({ subscriber: 'order-service', key, position: i, envelope: env('StockReserved', key, i) as never });
    }
    // One batch in any order (startup rebuild): lanes sort by position before sending.
    s.add([...ds.slice(3), ...ds.slice(0, 3)]);
    await until(() => acked.length === 6);
    await s.stop();
    const orderOf = (k: string) => acked.filter((p) => (p % 2 === 0 ? 'a' : 'b') === k);
    expect(orderOf('a')).toEqual([2, 4, 6]);
    expect(orderOf('b')).toEqual([1, 3, 5]);
  });

  it('a failing lane does not block other lanes', async () => {
    const acked: string[] = [];
    const fetchImpl = (async (url: string, init: RequestInit) => {
      const e = JSON.parse(String(init.body));
      if (e.key === 'stuck') return new Response('{}', { status: 500 });
      return new Response('{}', { status: url.endsWith('/payment-service') ? 200 : 200 });
    }) as unknown as typeof fetch;
    const s = new Scheduler(
      { ack: async (sub, p) => void acked.push(`${sub}:${p}`) },
      { transportUrl: 'http://t', logger: silent, fetchImpl, delay: () => 5 },
    );
    s.add([
      { subscriber: 'payment-service', key: 'stuck', position: 1, envelope: env('PaymentRequested', 'stuck', 1) as never },
      { subscriber: 'payment-service', key: 'ok', position: 2, envelope: env('PaymentRequested', 'ok', 2) as never },
      { subscriber: 'order-service', key: 'stuck', position: 3, envelope: env('StockReserved', 'stuck', 3) as never },
    ]);
    await until(() => acked.length === 1);
    expect(acked).toEqual(['payment-service:2']);
    expect(s.size).toBe(2);
    await s.stop();
  });

  it('ignores a delivery it already holds', async () => {
    let sends = 0;
    const fetchImpl = (async () => {
      sends++;
      await new Promise((r) => setTimeout(r, 20));
      return new Response('{}', { status: 200 });
    }) as unknown as typeof fetch;
    const acked: number[] = [];
    const s = new Scheduler(
      { ack: async (_s, p) => void acked.push(p) },
      { transportUrl: 'http://t', logger: silent, fetchImpl },
    );
    const d = { subscriber: 'inventory-service', key: 'k', position: 7, envelope: env('OrderPlaced', 'k', 7) as never };
    s.add([d]);
    s.add([d]);
    await until(() => acked.length === 1);
    await new Promise((r) => setTimeout(r, 50));
    expect(sends).toBe(1);
    await s.stop();
  });
});
