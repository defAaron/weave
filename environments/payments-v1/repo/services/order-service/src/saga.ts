// The order saga state machine (CONTRACTS.md §9.2) as a pure function. No I/O here: the store
// loads the order under a row lock, calls applySaga, and persists the outcome plus its event in
// one transaction.

import type { ProducedEventType } from './events.js';

export const ORDER_STATES = ['PENDING', 'RESERVED', 'PAID', 'CONFIRMED', 'CANCELLED'] as const;
export type OrderState = (typeof ORDER_STATES)[number];

export type LegacyStatus = 'PENDING' | 'CONFIRMED' | 'CANCELLED';

export const CANCEL_REASONS = [
  'customer_cancelled',
  'stock_rejected',
  'payment_failed',
  'reservation_expired',
] as const;
export type CancelReason = (typeof CANCEL_REASONS)[number];

export interface SagaOrder {
  order_id: string;
  sku: string;
  quantity: number;
  amount_minor: number;
  currency: string;
  state: OrderState;
  cancel_reason: CancelReason | null;
  reservation_id: string | null;
  payment_id: string | null;
}

/** A delivered event (by type, with its payload) or a customer cancel request. */
export type SagaInput =
  | { kind: 'event'; type: string; payload: Record<string, unknown> }
  | { kind: 'cancel' };

export interface OutgoingEvent {
  type: ProducedEventType;
  payload: Record<string, unknown>;
}

export interface SagaOutcome {
  order: SagaOrder;
  publish: OutgoingEvent;
}

/** Internal RESERVED and PAID are reported as PENDING by the legacy API (§9.1). */
export function legacyStatus(state: OrderState): LegacyStatus {
  switch (state) {
    case 'PENDING':
    case 'RESERVED':
    case 'PAID':
      return 'PENDING';
    case 'CONFIRMED':
      return 'CONFIRMED';
    case 'CANCELLED':
      return 'CANCELLED';
  }
}

export function isTerminal(state: OrderState): boolean {
  return state === 'CONFIRMED' || state === 'CANCELLED';
}

/** Customer cancellation is allowed only from PENDING or RESERVED. */
export function isCancellable(state: OrderState): boolean {
  return state === 'PENDING' || state === 'RESERVED';
}

/** The event published when an order is created (new → PENDING). */
export function orderPlacedEvent(order: SagaOrder): OutgoingEvent {
  return {
    type: 'OrderPlaced',
    payload: {
      order_id: order.order_id,
      sku: order.sku,
      quantity: order.quantity,
      amount_minor: order.amount_minor,
      currency: order.currency,
    },
  };
}

function optionalString(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function cancel(order: SagaOrder, reason: CancelReason): SagaOutcome {
  return {
    order: { ...order, state: 'CANCELLED', cancel_reason: reason },
    publish: { type: 'OrderCancelled', payload: { order_id: order.order_id, reason } },
  };
}

/**
 * Applies one input to an order. Returns the next order and the event to publish, or null when
 * the input matches no transition (the caller acknowledges and ignores it). Terminal states never
 * change.
 */
export function applySaga(order: SagaOrder, input: SagaInput): SagaOutcome | null {
  if (isTerminal(order.state)) return null;

  if (input.kind === 'cancel') {
    return isCancellable(order.state) ? cancel(order, 'customer_cancelled') : null;
  }

  const { type, payload } = input;
  switch (order.state) {
    case 'PENDING':
      if (type === 'StockReserved') {
        return {
          order: {
            ...order,
            state: 'RESERVED',
            reservation_id: optionalString(payload.reservation_id),
          },
          publish: {
            type: 'PaymentRequested',
            payload: {
              order_id: order.order_id,
              amount_minor: order.amount_minor,
              currency: order.currency,
            },
          },
        };
      }
      if (type === 'StockRejected') return cancel(order, 'stock_rejected');
      return null;

    case 'RESERVED':
      if (type === 'PaymentCaptured') {
        return {
          order: { ...order, state: 'PAID', payment_id: optionalString(payload.payment_id) },
          publish: {
            type: 'StockCommitRequested',
            payload: { order_id: order.order_id, reservation_id: order.reservation_id },
          },
        };
      }
      if (type === 'PaymentFailed') return cancel(order, 'payment_failed');
      if (type === 'ReservationExpired') return cancel(order, 'reservation_expired');
      return null;

    case 'PAID':
      if (type === 'StockCommitted') {
        return {
          order: { ...order, state: 'CONFIRMED' },
          publish: { type: 'OrderConfirmed', payload: { order_id: order.order_id } },
        };
      }
      if (type === 'StockCommitFailed') return cancel(order, 'reservation_expired');
      return null;

    default:
      return null;
  }
}
