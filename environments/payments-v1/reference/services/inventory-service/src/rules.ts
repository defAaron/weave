// Pure validation and decision logic for inventory-service (no I/O).

export const SKU_PATTERN = /^[A-Z0-9-]{1,32}$/;
export const MAX_ADMIN_QUANTITY = 1_000_000;

export type Validation<T> = { ok: true; value: T } | { ok: false; error: string };

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isIntIn(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;
}

export function isValidSku(sku: unknown): sku is string {
  return typeof sku === 'string' && SKU_PATTERN.test(sku);
}

/** POST /admin/stock body (§5.1). */
export function validateStockBody(body: unknown): Validation<{ sku: string; quantity: number }> {
  if (!isPlainObject(body)) return { ok: false, error: 'body must be a JSON object' };
  if (!isValidSku(body.sku)) return { ok: false, error: 'sku must match ^[A-Z0-9-]{1,32}$' };
  if (!isIntIn(body.quantity, 0, MAX_ADMIN_QUANTITY)) {
    return { ok: false, error: `quantity must be an integer between 0 and ${MAX_ADMIN_QUANTITY}` };
  }
  return { ok: true, value: { sku: body.sku, quantity: body.quantity } };
}

export interface IncomingEvent {
  event_id: string;
  type: string;
  order_id: string | null;
  payload: Record<string, unknown>;
}

/** Returns null when the body is not an envelope (no string event_id/type). */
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

export const CONSUMED_TYPES = ['OrderPlaced', 'StockCommitRequested', 'OrderCancelled'] as const;

export function isConsumedType(type: string): boolean {
  return (CONSUMED_TYPES as readonly string[]).includes(type);
}

/** sku and quantity of an OrderPlaced payload, or null if they are not valid (§2). */
export function orderPlacedLine(payload: Record<string, unknown>): { sku: string; quantity: number } | null {
  if (!isValidSku(payload.sku) || !isIntIn(payload.quantity, 1, 100)) return null;
  return { sku: payload.sku, quantity: payload.quantity };
}

export type ReservationState = 'active' | 'committed' | 'released' | 'expired' | 'rejected' | 'cancelled';

export type CommitDecision =
  | { kind: 'commit' }
  | { kind: 'expire_then_fail' }
  | { kind: 'fail'; reason: 'reservation_expired' | 'reservation_released' }
  | { kind: 'already_committed' }
  | { kind: 'ignore' };

/**
 * StockCommitRequested on a reservation (REQ-INV-5). An `active` reservation whose expiry time has
 * passed is expired, not committed, even if the expiry sweeper has not reached it yet: commit and
 * expiry are decided under the same row lock, so they are mutually exclusive.
 */
export function decideCommit(state: ReservationState, expiresAt: Date | null, now: Date): CommitDecision {
  switch (state) {
    case 'active':
      return expiresAt !== null && expiresAt.getTime() <= now.getTime()
        ? { kind: 'expire_then_fail' }
        : { kind: 'commit' };
    case 'expired':
      return { kind: 'fail', reason: 'reservation_expired' };
    case 'released':
      return { kind: 'fail', reason: 'reservation_released' };
    case 'committed':
      return { kind: 'already_committed' };
    default:
      return { kind: 'ignore' };
  }
}
