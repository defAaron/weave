// Envelope checks (CONTRACTS.md §3.1) and subscriptions (§3.2, REQ-EVT-4). Pure functions.
//
// alt-a keeps the routing table per subscriber (what each consumer subscribes to) and derives the
// per-type fan-out from it.

export const SUBSCRIPTIONS: Readonly<Record<string, readonly string[]>> = Object.freeze({
  'order-service': [
    'StockReserved',
    'StockRejected',
    'ReservationExpired',
    'PaymentCaptured',
    'PaymentFailed',
    'StockCommitted',
    'StockCommitFailed',
  ],
  'inventory-service': ['OrderPlaced', 'StockCommitRequested', 'OrderCancelled'],
  'payment-service': ['PaymentRequested', 'OrderCancelled'],
});

/** Every event type of §3.2, including OrderConfirmed (accepted, routed to nobody). */
export const EVENT_TYPES: ReadonlySet<string> = new Set([
  'OrderPlaced',
  'StockReserved',
  'StockRejected',
  'ReservationExpired',
  'PaymentRequested',
  'PaymentCaptured',
  'PaymentFailed',
  'StockCommitRequested',
  'StockCommitted',
  'StockCommitFailed',
  'OrderConfirmed',
  'OrderCancelled',
]);

/** Subscribers of a type, in a fixed order. */
export function subscribersOf(type: string): string[] {
  return Object.keys(SUBSCRIPTIONS)
    .filter((s) => SUBSCRIPTIONS[s].includes(type))
    .sort();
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

const UUID = /^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$/;

const REQUIRED_STRINGS = ['event_id', 'type', 'key', 'producer', 'occurred_at'] as const;

/** Returns the envelope, or the reason the body is not a valid envelope (→ 400). */
export function checkEnvelope(body: unknown): Envelope | string {
  if (body === null || typeof body !== 'object' || Array.isArray(body)) return 'body must be an object';
  const b = body as Record<string, unknown>;
  for (const field of REQUIRED_STRINGS) {
    if (typeof b[field] !== 'string' || (b[field] as string).length === 0) return `missing or empty ${field}`;
  }
  if (!UUID.test(b.event_id as string)) return 'event_id is not a UUID';
  if (!EVENT_TYPES.has(b.type as string)) return `unsupported type ${String(b.type)}`;
  if (!Number.isFinite(Date.parse(b.occurred_at as string))) return 'occurred_at is not a timestamp';
  const p = b.payload;
  if (p === null || typeof p !== 'object' || Array.isArray(p)) return 'payload must be an object';
  return b as Envelope;
}
