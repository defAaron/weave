// Event envelope (CONTRACTS.md §3.1) and deterministic event ids (REQ-EVT-2).

import { v5 as uuidv5 } from 'uuid';

export const EVENT_NAMESPACE = '6f1c7d3e-2b8a-4e59-9a41-3c5d7e9f0b12';
export const PRODUCER = 'order-service';

export const PRODUCED_EVENT_TYPES = [
  'OrderPlaced',
  'PaymentRequested',
  'StockCommitRequested',
  'OrderConfirmed',
  'OrderCancelled',
] as const;
export type ProducedEventType = (typeof PRODUCED_EVENT_TYPES)[number];

/** Event types routed to order-service (CONTRACTS.md §3.2). */
export const CONSUMED_EVENT_TYPES = [
  'StockReserved',
  'StockRejected',
  'ReservationExpired',
  'PaymentCaptured',
  'PaymentFailed',
  'StockCommitted',
  'StockCommitFailed',
] as const;
export type ConsumedEventType = (typeof CONSUMED_EVENT_TYPES)[number];

export function isConsumedEventType(type: string): type is ConsumedEventType {
  return (CONSUMED_EVENT_TYPES as readonly string[]).includes(type);
}

export interface Envelope {
  event_id: string;
  type: string;
  key: string;
  producer: string;
  occurred_at: string;
  payload: Record<string, unknown>;
}

/** UUIDv5 of "<type>:<order_id>" in the contract namespace. */
export function eventId(type: string, orderId: string): string {
  return uuidv5(`${type}:${orderId}`, EVENT_NAMESPACE);
}

export function buildEnvelope(
  type: ProducedEventType,
  orderId: string,
  payload: Record<string, unknown>,
  occurredAt: Date,
): Envelope {
  return {
    event_id: eventId(type, orderId),
    type,
    key: orderId,
    producer: PRODUCER,
    occurred_at: occurredAt.toISOString(),
    payload: { ...payload, order_id: orderId },
  };
}

export interface IncomingEvent {
  event_id: string;
  type: string;
  order_id: string | null;
  payload: Record<string, unknown>;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Extracts what order-service needs from a delivered envelope. Returns null when the body is not
 * an envelope at all (no string event_id/type). Unknown fields are ignored (REQ-GEN-6).
 */
export function parseIncomingEvent(body: unknown): IncomingEvent | null {
  if (!isPlainObject(body)) return null;
  const { event_id, type, key } = body;
  if (typeof event_id !== 'string' || event_id === '' || typeof type !== 'string' || type === '') {
    return null;
  }
  const payload = isPlainObject(body.payload) ? body.payload : {};
  let orderId: string | null = null;
  if (typeof payload.order_id === 'string' && payload.order_id !== '') orderId = payload.order_id;
  else if (typeof key === 'string' && key !== '') orderId = key;
  return { event_id, type, order_id: orderId, payload };
}
