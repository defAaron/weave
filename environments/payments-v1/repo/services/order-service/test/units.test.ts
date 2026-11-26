import { createHash } from 'node:crypto';
import { describe, expect, it } from 'vitest';
import { loadConfig } from '../src/config.js';
import {
  EVENT_NAMESPACE,
  buildEnvelope,
  eventId,
  parseIncomingEvent,
} from '../src/events.js';
import { backoffMs } from '../src/outbox.js';
import {
  sameCreateRequest,
  validateCreateOrder,
  validateIdempotencyKey,
} from '../src/validation.js';

/** Independent RFC 4122 UUIDv5 implementation used to cross-check the service. */
function referenceUuidV5(name: string, namespace: string): string {
  const ns = Buffer.from(namespace.replace(/-/g, ''), 'hex');
  const hash = createHash('sha1').update(Buffer.concat([ns, Buffer.from(name, 'utf8')])).digest();
  const bytes = hash.subarray(0, 16);
  bytes[6] = (bytes[6] & 0x0f) | 0x50;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = bytes.toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

const ORDER_ID = '9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a';

describe('event ids (REQ-EVT-2)', () => {
  it('is UUIDv5("<type>:<order_id>") in the contract namespace', () => {
    for (const type of ['OrderPlaced', 'PaymentRequested', 'OrderCancelled']) {
      const id = eventId(type, ORDER_ID);
      expect(id).toBe(referenceUuidV5(`${type}:${ORDER_ID}`, EVENT_NAMESPACE));
      expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    }
  });

  it('is deterministic and differs per type and order', () => {
    expect(eventId('OrderPlaced', ORDER_ID)).toBe(eventId('OrderPlaced', ORDER_ID));
    expect(eventId('OrderPlaced', ORDER_ID)).not.toBe(eventId('OrderCancelled', ORDER_ID));
    expect(eventId('OrderPlaced', ORDER_ID)).not.toBe(
      eventId('OrderPlaced', '00000000-0000-4000-8000-000000000000'),
    );
  });
});

describe('envelope (§3.1)', () => {
  it('has the contract fields', () => {
    const at = new Date('2026-11-25T12:00:00.000Z');
    expect(buildEnvelope('OrderConfirmed', ORDER_ID, {}, at)).toEqual({
      event_id: eventId('OrderConfirmed', ORDER_ID),
      type: 'OrderConfirmed',
      key: ORDER_ID,
      producer: 'order-service',
      occurred_at: '2026-11-25T12:00:00.000Z',
      payload: { order_id: ORDER_ID },
    });
  });
});

describe('parseIncomingEvent', () => {
  it('extracts id, type, order id, payload and ignores unknown fields', () => {
    const parsed = parseIncomingEvent({
      event_id: 'e1',
      type: 'StockReserved',
      key: ORDER_ID,
      producer: 'inventory-service',
      occurred_at: '2026-11-25T12:00:00.000Z',
      payload: { order_id: ORDER_ID, reservation_id: 'r1', extra: true },
      unknown: 1,
    });
    expect(parsed).toEqual({
      event_id: 'e1',
      type: 'StockReserved',
      order_id: ORDER_ID,
      payload: { order_id: ORDER_ID, reservation_id: 'r1', extra: true },
    });
  });

  it('falls back to key for the order id', () => {
    expect(parseIncomingEvent({ event_id: 'e', type: 'T', key: 'k', payload: {} })?.order_id).toBe(
      'k',
    );
  });

  it.each([null, 'x', [], {}, { event_id: 'e' }, { type: 'T' }, { event_id: 1, type: 'T' }])(
    'rejects non-envelopes: %j',
    (body) => {
      expect(parseIncomingEvent(body)).toBeNull();
    },
  );
});

describe('validateCreateOrder', () => {
  const valid = { customer_id: 'c-1', sku: 'SKU-1', quantity: 1, amount_minor: 1999, currency: 'EUR' };

  it('accepts a valid body and drops unknown fields', () => {
    expect(validateCreateOrder({ ...valid, note: 'x' })).toEqual({ ok: true, value: valid });
  });

  it('accepts boundary values', () => {
    for (const patch of [
      { quantity: 100 },
      { amount_minor: 1 },
      { amount_minor: 1_000_000_000 },
      { sku: 'A' },
      { sku: 'A'.repeat(32) },
      { sku: '0-9-Z' },
    ]) {
      expect(validateCreateOrder({ ...valid, ...patch }).ok).toBe(true);
    }
  });

  it.each([
    ['missing customer_id', { customer_id: undefined }],
    ['empty customer_id', { customer_id: '' }],
    ['numeric customer_id', { customer_id: 42 }],
    ['lowercase sku', { sku: 'sku-1' }],
    ['long sku', { sku: 'A'.repeat(33) }],
    ['empty sku', { sku: '' }],
    ['sku with space', { sku: 'A B' }],
    ['quantity 0', { quantity: 0 }],
    ['quantity 101', { quantity: 101 }],
    ['fractional quantity', { quantity: 1.5 }],
    ['string quantity', { quantity: '1' }],
    ['amount 0', { amount_minor: 0 }],
    ['negative amount', { amount_minor: -5 }],
    ['amount too large', { amount_minor: 1_000_000_001 }],
    ['fractional amount', { amount_minor: 19.99 }],
    ['string amount', { amount_minor: '1999' }],
    ['lowercase currency', { currency: 'eur' }],
    ['long currency', { currency: 'EURO' }],
    ['missing currency', { currency: undefined }],
  ])('rejects %s', (_name, patch) => {
    const result = validateCreateOrder({ ...valid, ...patch });
    expect(result.ok).toBe(false);
    if (!result.ok) expect(typeof result.error).toBe('string');
  });

  it.each([undefined, null, 'x', 5, []])('rejects non-object body %j', (body) => {
    expect(validateCreateOrder(body).ok).toBe(false);
  });

  it('compares requests field by field', () => {
    expect(sameCreateRequest(valid, { ...valid })).toBe(true);
    expect(sameCreateRequest(valid, { ...valid, amount_minor: 2000 })).toBe(false);
  });
});

describe('validateIdempotencyKey', () => {
  it('absent header means no key', () => {
    expect(validateIdempotencyKey(undefined)).toEqual({ ok: true, value: null });
  });
  it('accepts a key', () => {
    expect(validateIdempotencyKey('k-1')).toEqual({ ok: true, value: 'k-1' });
  });
  it('rejects empty, overlong, and repeated keys', () => {
    expect(validateIdempotencyKey('').ok).toBe(false);
    expect(validateIdempotencyKey('k'.repeat(256)).ok).toBe(false);
    expect(validateIdempotencyKey(['a', 'b']).ok).toBe(false);
  });
});

describe('outbox backoff', () => {
  it('starts at 100 ms, doubles, and is capped at 2 s', () => {
    expect([1, 2, 3, 4, 5, 6, 20].map(backoffMs)).toEqual([100, 200, 400, 800, 1600, 2000, 2000]);
  });
});

describe('config', () => {
  it('has contract defaults', () => {
    expect(loadConfig({})).toMatchObject({
      port: 8081,
      eventDeliveryUrl: 'http://localhost:8084',
    });
  });
  it('reads env and trims trailing slashes', () => {
    const c = loadConfig({
      PORT: '9000',
      DATABASE_URL: 'postgres://u:p@db:5432/orders',
      EVENT_DELIVERY_URL: 'http://event-delivery:8084/',
    });
    expect(c).toMatchObject({
      port: 9000,
      databaseUrl: 'postgres://u:p@db:5432/orders',
      eventDeliveryUrl: 'http://event-delivery:8084',
    });
  });
  it('rejects an invalid port', () => {
    expect(() => loadConfig({ PORT: 'abc' })).toThrow();
  });
});
