import { describe, expect, it } from 'vitest';
import { decideCommit, orderPlacedLine, parseIncomingEvent, validateStockBody } from '../src/rules.js';
import { publishBackoffMs } from '../src/outbox.js';

const T = new Date('2026-11-25T12:00:00.000Z');
const later = new Date(T.getTime() + 1000);
const earlier = new Date(T.getTime() - 1000);

describe('validateStockBody', () => {
  it('accepts valid bodies and ignores unknown fields', () => {
    expect(validateStockBody({ sku: 'SKU-1', quantity: 0, x: 1 })).toEqual({ ok: true, value: { sku: 'SKU-1', quantity: 0 } });
    expect(validateStockBody({ sku: 'A', quantity: 1_000_000 }).ok).toBe(true);
  });
  it.each([
    [{ sku: 'sku-1', quantity: 1 }],
    [{ sku: 'A'.repeat(33), quantity: 1 }],
    [{ sku: 'A', quantity: -1 }],
    [{ sku: 'A', quantity: 1_000_001 }],
    [{ sku: 'A', quantity: 1.5 }],
    [{ sku: 'A', quantity: '3' }],
    [null],
  ])('rejects %j', (body) => {
    expect(validateStockBody(body).ok).toBe(false);
  });
});

describe('event parsing', () => {
  it('takes order_id from the payload, falling back to key', () => {
    expect(parseIncomingEvent({ event_id: 'e', type: 'OrderPlaced', key: 'k', payload: { order_id: 'o' } })?.order_id).toBe('o');
    expect(parseIncomingEvent({ event_id: 'e', type: 'OrderPlaced', key: 'k' })?.order_id).toBe('k');
    expect(parseIncomingEvent({ type: 'OrderPlaced' })).toBeNull();
  });
  it('validates OrderPlaced lines', () => {
    expect(orderPlacedLine({ sku: 'A-1', quantity: 100 })).toEqual({ sku: 'A-1', quantity: 100 });
    expect(orderPlacedLine({ sku: 'A-1', quantity: 101 })).toBeNull();
    expect(orderPlacedLine({ sku: 'a', quantity: 1 })).toBeNull();
  });
});

describe('decideCommit (REQ-INV-5)', () => {
  it('commits only an active, unexpired reservation', () => {
    expect(decideCommit('active', later, T)).toEqual({ kind: 'commit' });
    expect(decideCommit('active', earlier, T)).toEqual({ kind: 'expire_then_fail' });
    expect(decideCommit('active', T, T)).toEqual({ kind: 'expire_then_fail' });
  });
  it('fails expired and released reservations with the matching reason', () => {
    expect(decideCommit('expired', earlier, T)).toEqual({ kind: 'fail', reason: 'reservation_expired' });
    expect(decideCommit('released', later, T)).toEqual({ kind: 'fail', reason: 'reservation_released' });
  });
  it('is idempotent for committed and ignores non-reservations', () => {
    expect(decideCommit('committed', earlier, T)).toEqual({ kind: 'already_committed' });
    expect(decideCommit('rejected', null, T)).toEqual({ kind: 'ignore' });
    expect(decideCommit('cancelled', null, T)).toEqual({ kind: 'ignore' });
  });
});

describe('publishBackoffMs', () => {
  it('is bounded', () => {
    expect(publishBackoffMs(1)).toBe(50);
    expect(publishBackoffMs(100)).toBe(1000);
  });
});
