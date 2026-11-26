// Unit tests for alt-b inventory-service pure rules.

import { describe, expect, it } from 'vitest';
import { answerCommit, parseEvent, parseOrderLine, parseStockBody, reservationIdFor } from '../src/rules.js';

describe('parseOrderLine', () => {
  it('accepts valid lines, flags impossible SKUs, ignores bad quantities', () => {
    expect(parseOrderLine({ sku: 'SKU-1', quantity: 3 })).toEqual({ sku: 'SKU-1', quantity: 3, skuValid: true });
    expect(parseOrderLine({ sku: 'lower', quantity: 3 })).toEqual({ sku: 'lower', quantity: 3, skuValid: false });
    expect(parseOrderLine({ sku: 'SKU-1', quantity: 0 })).toBeNull();
    expect(parseOrderLine({ sku: 'SKU-1', quantity: 101 })).toBeNull();
    expect(parseOrderLine({ quantity: 1 })).toBeNull();
  });
});

describe('parseStockBody', () => {
  it('validates sku and quantity bounds', () => {
    expect(parseStockBody({ sku: 'A', quantity: 0 })).toEqual({ sku: 'A', quantity: 0 });
    expect(typeof parseStockBody({ sku: 'A', quantity: 1_000_001 })).toBe('string');
    expect(typeof parseStockBody({ sku: 'a', quantity: 1 })).toBe('string');
  });
});

describe('parseEvent', () => {
  it('takes the order id from the payload or the key; null for unusable bodies', () => {
    expect(parseEvent({ event_id: 'e', type: 'OrderPlaced', key: 'k', payload: { order_id: 'o' } })?.orderId).toBe('o');
    expect(parseEvent({ event_id: 'e', type: 'OrderPlaced', key: 'k', payload: {} })?.orderId).toBe('k');
    expect(parseEvent({ type: 'OrderPlaced', key: 'k' })).toBeNull();
    expect(parseEvent([1])).toBeNull();
  });
});

describe('answerCommit', () => {
  it('commits active holds and reports why others fail', () => {
    expect(answerCommit('active')).toEqual({ kind: 'commit' });
    expect(answerCommit('expired')).toEqual({ kind: 'fail', reason: 'reservation_expired' });
    expect(answerCommit('released')).toEqual({ kind: 'fail', reason: 'reservation_released' });
    expect(answerCommit('committed')).toEqual({ kind: 'none' });
  });
});

describe('reservationIdFor', () => {
  it('is a stable lowercase UUID per order', () => {
    const id = reservationIdFor('9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a');
    expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    expect(reservationIdFor('9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a')).toBe(id);
  });
});
