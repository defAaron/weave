import { describe, expect, it } from 'vitest';
import { ROUTES, routeFor, validateEnvelope } from '../src/envelope.js';
import { BACKOFF_CAP_MS, backoffMs } from '../src/backoff.js';

const valid = {
  event_id: '5b0f0d4e-1b7a-5c43-9d0b-6f1f7d6f9a10',
  type: 'OrderPlaced',
  key: '9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a',
  producer: 'order-service',
  occurred_at: '2026-11-25T12:00:00.000Z',
  payload: { order_id: '9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a' },
};

describe('validateEnvelope', () => {
  it('accepts a valid envelope and keeps unknown fields', () => {
    const r = validateEnvelope({ ...valid, extra: 1 });
    expect(r.ok).toBe(true);
    if (r.ok) expect(r.envelope.extra).toBe(1);
  });

  it.each([
    ['not an object', [1]],
    ['missing event_id', { ...valid, event_id: undefined }],
    ['non-uuid event_id', { ...valid, event_id: '42' }],
    ['numeric event_id', { ...valid, event_id: 42 }],
    ['unknown type', { ...valid, type: 'OrderShipped' }],
    ['missing key', { ...valid, key: '' }],
    ['missing producer', { ...valid, producer: undefined }],
    ['bad occurred_at', { ...valid, occurred_at: 'yesterday' }],
    ['payload not an object', { ...valid, payload: [] }],
    ['null payload', { ...valid, payload: null }],
  ])('rejects %s', (_name, body) => {
    expect(validateEnvelope(body).ok).toBe(false);
  });
});

describe('routing (REQ-EVT-4)', () => {
  it('routes exactly per the contract table', () => {
    expect(ROUTES).toEqual({
      OrderPlaced: ['inventory-service'],
      StockReserved: ['order-service'],
      StockRejected: ['order-service'],
      ReservationExpired: ['order-service'],
      PaymentRequested: ['payment-service'],
      PaymentCaptured: ['order-service'],
      PaymentFailed: ['order-service'],
      StockCommitRequested: ['inventory-service'],
      StockCommitted: ['order-service'],
      StockCommitFailed: ['order-service'],
      OrderConfirmed: [],
      OrderCancelled: ['inventory-service', 'payment-service'],
    });
  });

  it('routes unknown and prototype names nowhere', () => {
    expect(routeFor('toString')).toEqual([]);
    expect(routeFor('Nope')).toEqual([]);
  });
});

describe('backoff (REQ-DEL-3)', () => {
  it('starts at most 200 ms and never exceeds 2 s', () => {
    expect(backoffMs(1, () => 0)).toBeLessThanOrEqual(200);
    for (let n = 1; n < 100; n++) {
      for (const r of [0, 0.5, 0.999]) {
        const d = backoffMs(n, () => r);
        expect(d).toBeGreaterThan(0);
        expect(d).toBeLessThanOrEqual(BACKOFF_CAP_MS);
      }
    }
    expect(backoffMs(50, () => 0)).toBe(BACKOFF_CAP_MS);
  });
});
