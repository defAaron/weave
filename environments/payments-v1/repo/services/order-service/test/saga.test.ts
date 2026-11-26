import { describe, expect, it } from 'vitest';
import {
  ORDER_STATES,
  applySaga,
  isCancellable,
  isTerminal,
  legacyStatus,
  orderPlacedEvent,
  type OrderState,
  type SagaInput,
  type SagaOrder,
} from '../src/saga.js';
import { CONSUMED_EVENT_TYPES } from '../src/events.js';

const ORDER_ID = '9f6c0a7e-3a51-4d8c-b2f0-0c1f2b3e4d5a';
const RESERVATION_ID = '0c1d2e3f-4a5b-4c6d-8e7f-8091a2b3c4d5';
const PAYMENT_ID = 'cap_7d3e2b8a';

function order(state: OrderState, extra: Partial<SagaOrder> = {}): SagaOrder {
  return {
    order_id: ORDER_ID,
    sku: 'SKU-1',
    quantity: 2,
    amount_minor: 1999,
    currency: 'EUR',
    state,
    cancel_reason: null,
    reservation_id: state === 'PENDING' ? null : RESERVATION_ID,
    payment_id: state === 'PAID' || state === 'CONFIRMED' ? PAYMENT_ID : null,
    ...extra,
  };
}

function event(type: string, payload: Record<string, unknown> = {}): SagaInput {
  return { kind: 'event', type, payload: { order_id: ORDER_ID, ...payload } };
}

const CANCEL: SagaInput = { kind: 'cancel' };

describe('legacy status mapping', () => {
  it.each([
    ['PENDING', 'PENDING'],
    ['RESERVED', 'PENDING'],
    ['PAID', 'PENDING'],
    ['CONFIRMED', 'CONFIRMED'],
    ['CANCELLED', 'CANCELLED'],
  ] as const)('%s → %s', (state, status) => {
    expect(legacyStatus(state)).toBe(status);
  });

  it('terminal and cancellable states', () => {
    expect(ORDER_STATES.filter(isTerminal)).toEqual(['CONFIRMED', 'CANCELLED']);
    expect(ORDER_STATES.filter(isCancellable)).toEqual(['PENDING', 'RESERVED']);
  });
});

describe('OrderPlaced', () => {
  it('carries sku, quantity, amount, currency', () => {
    expect(orderPlacedEvent(order('PENDING'))).toEqual({
      type: 'OrderPlaced',
      payload: { order_id: ORDER_ID, sku: 'SKU-1', quantity: 2, amount_minor: 1999, currency: 'EUR' },
    });
  });
});

describe('saga transitions (§9.2)', () => {
  it('PENDING + StockReserved → RESERVED, publishes PaymentRequested', () => {
    const out = applySaga(
      order('PENDING'),
      event('StockReserved', { reservation_id: RESERVATION_ID, sku: 'SKU-1', quantity: 2 }),
    );
    expect(out).toEqual({
      order: { ...order('PENDING'), state: 'RESERVED', reservation_id: RESERVATION_ID },
      publish: {
        type: 'PaymentRequested',
        payload: { order_id: ORDER_ID, amount_minor: 1999, currency: 'EUR' },
      },
    });
  });

  it('PENDING + StockRejected → CANCELLED (stock_rejected)', () => {
    const out = applySaga(order('PENDING'), event('StockRejected', { reason: 'unknown_sku' }));
    expect(out).toEqual({
      order: { ...order('PENDING'), state: 'CANCELLED', cancel_reason: 'stock_rejected' },
      publish: { type: 'OrderCancelled', payload: { order_id: ORDER_ID, reason: 'stock_rejected' } },
    });
  });

  it('RESERVED + PaymentCaptured → PAID, publishes StockCommitRequested', () => {
    const out = applySaga(
      order('RESERVED'),
      event('PaymentCaptured', { payment_id: PAYMENT_ID, amount_minor: 1999, currency: 'EUR' }),
    );
    expect(out).toEqual({
      order: { ...order('RESERVED'), state: 'PAID', payment_id: PAYMENT_ID },
      publish: {
        type: 'StockCommitRequested',
        payload: { order_id: ORDER_ID, reservation_id: RESERVATION_ID },
      },
    });
  });

  it('RESERVED + PaymentFailed → CANCELLED (payment_failed)', () => {
    const out = applySaga(order('RESERVED'), event('PaymentFailed', { reason: 'declined' }));
    expect(out?.order.state).toBe('CANCELLED');
    expect(out?.order.cancel_reason).toBe('payment_failed');
    expect(out?.publish).toEqual({
      type: 'OrderCancelled',
      payload: { order_id: ORDER_ID, reason: 'payment_failed' },
    });
  });

  it('RESERVED + ReservationExpired → CANCELLED (reservation_expired)', () => {
    const out = applySaga(
      order('RESERVED'),
      event('ReservationExpired', { reservation_id: RESERVATION_ID }),
    );
    expect(out?.order.state).toBe('CANCELLED');
    expect(out?.order.cancel_reason).toBe('reservation_expired');
    expect(out?.publish).toEqual({
      type: 'OrderCancelled',
      payload: { order_id: ORDER_ID, reason: 'reservation_expired' },
    });
  });

  it('PAID + StockCommitted → CONFIRMED, publishes OrderConfirmed', () => {
    const out = applySaga(order('PAID'), event('StockCommitted', { reservation_id: RESERVATION_ID }));
    expect(out).toEqual({
      order: { ...order('PAID'), state: 'CONFIRMED' },
      publish: { type: 'OrderConfirmed', payload: { order_id: ORDER_ID } },
    });
  });

  it('PAID + StockCommitFailed → CANCELLED (reservation_expired) for either reason', () => {
    for (const reason of ['reservation_expired', 'reservation_released']) {
      const out = applySaga(
        order('PAID'),
        event('StockCommitFailed', { reservation_id: RESERVATION_ID, reason }),
      );
      expect(out?.order.state).toBe('CANCELLED');
      expect(out?.order.cancel_reason).toBe('reservation_expired');
      expect(out?.order.payment_id).toBe(PAYMENT_ID);
      expect(out?.publish).toEqual({
        type: 'OrderCancelled',
        payload: { order_id: ORDER_ID, reason: 'reservation_expired' },
      });
    }
  });

  it.each(['PENDING', 'RESERVED'] as const)('%s + cancel → CANCELLED (customer_cancelled)', (s) => {
    const out = applySaga(order(s), CANCEL);
    expect(out).toEqual({
      order: { ...order(s), state: 'CANCELLED', cancel_reason: 'customer_cancelled' },
      publish: {
        type: 'OrderCancelled',
        payload: { order_id: ORDER_ID, reason: 'customer_cancelled' },
      },
    });
  });

  it.each(['PAID', 'CONFIRMED', 'CANCELLED'] as const)('%s + cancel is not allowed', (s) => {
    expect(applySaga(order(s), CANCEL)).toBeNull();
  });

  it('missing optional payload ids are stored as null', () => {
    expect(applySaga(order('PENDING'), event('StockReserved'))?.order.reservation_id).toBeNull();
    expect(applySaga(order('RESERVED'), event('PaymentCaptured'))?.order.payment_id).toBeNull();
  });

  it('does not mutate its input', () => {
    const before = order('PENDING');
    const copy = structuredClone(before);
    applySaga(before, event('StockReserved', { reservation_id: RESERVATION_ID }));
    expect(before).toEqual(copy);
  });
});

describe('events that match no transition are ignored', () => {
  const MATCHING: Record<OrderState, string[]> = {
    PENDING: ['StockReserved', 'StockRejected'],
    RESERVED: ['PaymentCaptured', 'PaymentFailed', 'ReservationExpired'],
    PAID: ['StockCommitted', 'StockCommitFailed'],
    CONFIRMED: [],
    CANCELLED: [],
  };
  const OTHER_TYPES = [
    'OrderPlaced',
    'PaymentRequested',
    'StockCommitRequested',
    'OrderConfirmed',
    'OrderCancelled',
    'SomethingElse',
  ];

  const cases: [OrderState, string][] = [];
  for (const state of ORDER_STATES) {
    for (const type of [...CONSUMED_EVENT_TYPES, ...OTHER_TYPES]) {
      if (!MATCHING[state].includes(type)) cases.push([state, type]);
    }
  }

  it.each(cases)('%s + %s → ignored', (state, type) => {
    expect(applySaga(order(state), event(type, { reason: 'declined' }))).toBeNull();
  });

  it('every consumed type matches exactly one non-terminal state', () => {
    for (const type of CONSUMED_EVENT_TYPES) {
      const states = ORDER_STATES.filter((s) => applySaga(order(s), event(type)) !== null);
      expect(states).toHaveLength(1);
    }
  });
});

describe('terminal states never change', () => {
  it.each(['CONFIRMED', 'CANCELLED'] as const)('%s ignores every input', (state) => {
    const o = order(state, { cancel_reason: state === 'CANCELLED' ? 'payment_failed' : null });
    for (const type of CONSUMED_EVENT_TYPES) {
      expect(applySaga(o, event(type))).toBeNull();
    }
    expect(applySaga(o, CANCEL)).toBeNull();
  });

  it('late PaymentCaptured after cancellation is ignored', () => {
    const cancelled = applySaga(order('RESERVED'), CANCEL)!.order;
    expect(applySaga(cancelled, event('PaymentCaptured', { payment_id: PAYMENT_ID }))).toBeNull();
  });
});

describe('full paths', () => {
  function run(start: SagaOrder, inputs: SagaInput[]) {
    let current = start;
    const published: string[] = [];
    for (const input of inputs) {
      const out = applySaga(current, input);
      if (out) {
        current = out.order;
        published.push(out.publish.type);
      }
    }
    return { order: current, published };
  }

  it('happy path, with duplicates and late events, publishes each type once', () => {
    const reserved = event('StockReserved', { reservation_id: RESERVATION_ID });
    const captured = event('PaymentCaptured', { payment_id: PAYMENT_ID });
    const committed = event('StockCommitted', { reservation_id: RESERVATION_ID });
    const { order: final, published } = run(order('PENDING'), [
      reserved,
      reserved,
      captured,
      reserved,
      captured,
      committed,
      event('ReservationExpired'),
      committed,
      CANCEL,
    ]);
    expect(final.state).toBe('CONFIRMED');
    expect(published).toEqual(['PaymentRequested', 'StockCommitRequested', 'OrderConfirmed']);
  });

  it('a cancelled order publishes OrderCancelled exactly once', () => {
    const { order: final, published } = run(order('PENDING'), [
      event('StockReserved', { reservation_id: RESERVATION_ID }),
      CANCEL,
      event('PaymentFailed'),
      event('ReservationExpired'),
      CANCEL,
    ]);
    expect(final.state).toBe('CANCELLED');
    expect(final.cancel_reason).toBe('customer_cancelled');
    expect(published).toEqual(['PaymentRequested', 'OrderCancelled']);
  });
});
