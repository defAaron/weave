// Envelope validation (CONTRACTS.md §3.1) and routing (§3.2, REQ-EVT-4). Pure functions.

export const SUBSCRIBERS = ['order-service', 'payment-service', 'inventory-service'] as const;
export type Subscriber = (typeof SUBSCRIBERS)[number];

/** Routing table: every event type of §3.2 and exactly the subscribers in its "Routed to" column. */
export const ROUTES: Readonly<Record<string, readonly Subscriber[]>> = Object.freeze({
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

export function isKnownType(type: string): boolean {
  return Object.hasOwn(ROUTES, type);
}

export function routeFor(type: string): readonly Subscriber[] {
  return isKnownType(type) ? ROUTES[type] : [];
}

export interface Envelope {
  event_id: string;
  type: string;
  key: string;
  producer: string;
  occurred_at: string;
  payload: Record<string, unknown>;
  [extra: string]: unknown;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function nonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0;
}

export type EnvelopeCheck = { ok: true; envelope: Envelope } | { ok: false; error: string };

/**
 * Validates a POST /publish body. A valid envelope has all six fields of §3.1 with the right
 * types, a UUID event_id, a parseable occurred_at, and a type from §3.2. Unknown fields are kept
 * and forwarded unchanged (REQ-GEN-6).
 */
export function validateEnvelope(body: unknown): EnvelopeCheck {
  if (!isPlainObject(body)) return { ok: false, error: 'body must be a JSON object' };
  const { event_id, type, key, producer, occurred_at, payload } = body;
  if (!nonEmptyString(event_id) || !UUID_RE.test(event_id)) {
    return { ok: false, error: 'event_id must be a UUID string' };
  }
  if (!nonEmptyString(type)) return { ok: false, error: 'type must be a non-empty string' };
  if (!isKnownType(type)) return { ok: false, error: `unknown event type: ${type}` };
  if (!nonEmptyString(key)) return { ok: false, error: 'key must be a non-empty string' };
  if (!nonEmptyString(producer)) return { ok: false, error: 'producer must be a non-empty string' };
  if (!nonEmptyString(occurred_at) || Number.isNaN(Date.parse(occurred_at))) {
    return { ok: false, error: 'occurred_at must be an RFC 3339 timestamp' };
  }
  if (!isPlainObject(payload)) return { ok: false, error: 'payload must be a JSON object' };
  return { ok: true, envelope: body as Envelope };
}
