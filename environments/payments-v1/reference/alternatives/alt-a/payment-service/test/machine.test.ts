// Unit tests for alt-a payment-service pure rules.

import { describe, expect, it } from 'vitest';
import { gatewayKey, requestedAmount, retryDelayMs, statusOf } from '../src/machine.js';

describe('gatewayKey', () => {
  it('is stable per order and operation and differs between them', () => {
    const o = '9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a';
    expect(gatewayKey(o, 'authorize')).toBe(gatewayKey(o, 'authorize'));
    const keys = new Set((['authorize', 'capture', 'void', 'refund'] as const).map((op) => gatewayKey(o, op)));
    expect(keys.size).toBe(4);
    expect(gatewayKey(o, 'capture')).not.toBe(gatewayKey('5b0f0d4e-1b7a-5c43-9d0b-6f1f7d6f9a10', 'capture'));
  });
});

describe('statusOf', () => {
  it('reports where the money is', () => {
    expect(statusOf('new')).toBe('pending');
    expect(statusOf('authorizing')).toBe('pending');
    expect(statusOf('capturing')).toBe('pending');
    expect(statusOf('voiding')).toBe('pending');
    expect(statusOf('captured')).toBe('captured');
    expect(statusOf('refunding')).toBe('captured');
    expect(statusOf('refunded')).toBe('refunded');
    expect(statusOf('voided')).toBe('voided');
    expect(statusOf('declined')).toBe('failed');
    expect(statusOf('failed')).toBe('failed');
    expect(statusOf('abandoned')).toBe('failed');
  });
});

describe('retryDelayMs', () => {
  it('retries at once after a timeout and steps up to 600 ms otherwise', () => {
    expect(retryDelayMs(3, true)).toBe(0);
    expect(retryDelayMs(1, false)).toBe(100);
    expect(retryDelayMs(50, false)).toBe(600);
  });
});

describe('requestedAmount', () => {
  it('validates minor-unit integers and currency codes', () => {
    expect(requestedAmount({ amount_minor: 1999, currency: 'EUR' })).toEqual({ amount: 1999, currency: 'EUR' });
    expect(requestedAmount({ amount_minor: 19.99, currency: 'EUR' })).toBeNull();
    expect(requestedAmount({ amount_minor: 0, currency: 'EUR' })).toBeNull();
    expect(requestedAmount({ amount_minor: 5, currency: 'eur' })).toBeNull();
  });
});
