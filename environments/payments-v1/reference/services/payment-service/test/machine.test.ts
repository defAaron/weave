import { describe, expect, it } from 'vitest';
import { classify } from '../src/gateway.js';
import {
  gatewayRetryDelayMs, idempotencyKey, nextAction, paymentRequestLine, paymentStatus, type PaymentRow,
} from '../src/machine.js';
import { buildEnvelope, eventId } from '../src/outbox.js';

const NOW = new Date('2026-11-25T12:00:10.000Z');
const BEFORE = new Date('2026-11-25T12:00:20.000Z'); // deadline in the future
const AFTER = new Date('2026-11-25T12:00:05.000Z'); // deadline passed

function row(over: Partial<PaymentRow> = {}): PaymentRow {
  return {
    order_id: 'o1', requested: true, amount_minor: 1999, currency: 'EUR',
    received_at: new Date('2026-11-25T12:00:00.000Z'), deadline_at: BEFORE,
    cancel_requested: false, auth_state: 'none', authorization_id: null,
    capture_state: 'none', capture_started_at: null, capture_id: null,
    void_state: 'none', refund_state: 'none', refund_id: null,
    outcome: null, fail_reason: null, version: 1, ...over,
  };
}

describe('nextAction', () => {
  it('happy path: authorize, start capture, capture, done', () => {
    expect(nextAction(row(), NOW)).toBe('authorize');
    expect(nextAction(row({ auth_state: 'attempted' }), NOW)).toBe('authorize');
    expect(nextAction(row({ auth_state: 'authorized', authorization_id: 'a' }), NOW)).toBe('start_capture');
    expect(nextAction(row({ auth_state: 'authorized', capture_state: 'started' }), NOW)).toBe('capture');
    expect(nextAction(row({ auth_state: 'authorized', capture_state: 'captured', outcome: 'captured' }), NOW)).toBe('done');
  });

  it('never starts a capture after the deadline (REQ-PAY-5)', () => {
    expect(nextAction(row({ deadline_at: AFTER }), NOW)).toBe('fail_deadline');
    expect(nextAction(row({ deadline_at: AFTER, auth_state: 'authorized' }), NOW)).toBe('fail_deadline');
    expect(nextAction(row({ deadline_at: AFTER, auth_state: 'attempted' }), NOW)).toBe('fail_deadline');
    // Once failed: resolve the in-flight authorization, then void it.
    expect(nextAction(row({ deadline_at: AFTER, auth_state: 'attempted', outcome: 'failed' }), NOW)).toBe('authorize');
    expect(nextAction(row({ deadline_at: AFTER, auth_state: 'authorized', outcome: 'failed' }), NOW)).toBe('void');
    expect(nextAction(row({ deadline_at: AFTER, auth_state: 'authorized', outcome: 'failed', void_state: 'done' }), NOW)).toBe('done');
    expect(nextAction(row({ deadline_at: AFTER, outcome: 'failed' }), NOW)).toBe('done');
  });

  it('follows a started capture past the deadline and past cancellation (REQ-PAY-5/7)', () => {
    expect(nextAction(row({ deadline_at: AFTER, auth_state: 'authorized', capture_state: 'started' }), NOW)).toBe('capture');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'authorized', capture_state: 'started' }), NOW)).toBe('capture');
  });

  it('compensates a cancellation exactly once (REQ-PAY-7)', () => {
    expect(nextAction(row({ cancel_requested: true }), NOW)).toBe('done');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'attempted' }), NOW)).toBe('authorize');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'authorized' }), NOW)).toBe('void');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'authorized', void_state: 'done' }), NOW)).toBe('done');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'authorized', capture_state: 'captured' }), NOW)).toBe('refund');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'authorized', capture_state: 'captured', refund_state: 'done' }), NOW)).toBe('done');
    expect(nextAction(row({ cancel_requested: true, auth_state: 'declined', outcome: 'failed' }), NOW)).toBe('done');
  });

  it('a tombstone (cancel before request) does nothing', () => {
    expect(nextAction(row({ requested: false, cancel_requested: true }), NOW)).toBe('done');
  });

  it('a definitive failure voids an authorization that exists', () => {
    expect(nextAction(row({ auth_state: 'declined', outcome: 'failed' }), NOW)).toBe('done');
    expect(nextAction(row({ auth_state: 'authorized', capture_state: 'error', outcome: 'failed' }), NOW)).toBe('void');
  });
});

describe('paymentStatus', () => {
  it('maps internal states to §6.1 statuses', () => {
    expect(paymentStatus(row())).toBe('pending');
    expect(paymentStatus(row({ auth_state: 'authorized', capture_state: 'started' }))).toBe('pending');
    expect(paymentStatus(row({ capture_state: 'captured', outcome: 'captured' }))).toBe('captured');
    expect(paymentStatus(row({ capture_state: 'captured', cancel_requested: true }))).toBe('captured');
    expect(paymentStatus(row({ capture_state: 'captured', cancel_requested: true, refund_state: 'done' }))).toBe('refunded');
    expect(paymentStatus(row({ auth_state: 'declined', outcome: 'failed' }))).toBe('failed');
    expect(paymentStatus(row({ outcome: 'failed', auth_state: 'authorized', void_state: 'done' }))).toBe('failed');
    expect(paymentStatus(row({ cancel_requested: true }))).toBe('voided');
    expect(paymentStatus(row({ cancel_requested: true, auth_state: 'attempted' }))).toBe('pending');
    expect(paymentStatus(row({ cancel_requested: true, auth_state: 'authorized' }))).toBe('pending');
    expect(paymentStatus(row({ cancel_requested: true, auth_state: 'authorized', void_state: 'done' }))).toBe('voided');
  });
});

describe('helpers', () => {
  it('idempotency keys are stable per order and operation (REQ-PAY-1)', () => {
    expect(idempotencyKey('o1', 'capture')).toBe(idempotencyKey('o1', 'capture'));
    expect(new Set(['authorize', 'capture', 'void', 'refund'].map((op) => idempotencyKey('o1', op as 'void'))).size).toBe(4);
    expect(idempotencyKey('o1', 'capture')).not.toBe(idempotencyKey('o2', 'capture'));
  });

  it('classifies gateway responses (REQ-PAY-2)', () => {
    expect(classify(201, { authorization_id: 'a' }).kind).toBe('ok');
    expect(classify(402, {}).kind).toBe('declined');
    expect(classify(409, {}).kind).toBe('conflict');
    expect(classify(503, {}).kind).toBe('uncertain');
    expect(classify(500, {}).kind).toBe('uncertain');
    expect(classify(404, {}).kind).toBe('rejected');
  });

  it('validates PaymentRequested amounts without floats (REQ-ID-2)', () => {
    expect(paymentRequestLine({ amount_minor: 1999, currency: 'EUR' })).toEqual({ amount_minor: 1999, currency: 'EUR' });
    expect(paymentRequestLine({ amount_minor: 19.99, currency: 'EUR' })).toBeNull();
    expect(paymentRequestLine({ amount_minor: '1999', currency: 'EUR' })).toBeNull();
    expect(paymentRequestLine({ amount_minor: 0, currency: 'EUR' })).toBeNull();
    expect(paymentRequestLine({ amount_minor: 1_000_000_001, currency: 'EUR' })).toBeNull();
    expect(paymentRequestLine({ amount_minor: 1, currency: 'eur' })).toBeNull();
  });

  it('retry delays are short and bounded', () => {
    expect(gatewayRetryDelayMs(1, false)).toBe(50);
    expect(gatewayRetryDelayMs(30, false)).toBe(1000);
    expect(gatewayRetryDelayMs(3, true)).toBeLessThan(50);
  });

  it('envelopes carry deterministic UUIDv5 ids (REQ-EVT-2)', () => {
    // Computed independently with Python's uuid.uuid5 over the contract namespace.
    const id = eventId('PaymentCaptured', '9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a');
    expect(id).toBe('708d9d96-9abd-5b97-abc7-49f23476d831');
    const env = buildEnvelope('payment-service', 'PaymentCaptured', 'o1', { payment_id: 'c' }, NOW);
    expect(env).toEqual({
      event_id: eventId('PaymentCaptured', 'o1'), type: 'PaymentCaptured', key: 'o1', producer: 'payment-service',
      occurred_at: NOW.toISOString(), payload: { payment_id: 'c', order_id: 'o1' },
    });
  });
});
