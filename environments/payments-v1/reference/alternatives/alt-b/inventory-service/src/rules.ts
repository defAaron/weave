// Pure rules of inventory-service (alt-b).

import { v5 as uuidv5 } from 'uuid';

export const SKU_RE = /^[A-Z0-9-]{1,32}$/;

export function isSku(v: unknown): v is string {
  return typeof v === 'string' && SKU_RE.test(v);
}

function isInt(v: unknown, min: number, max: number): v is number {
  return typeof v === 'number' && Number.isInteger(v) && v >= min && v <= max;
}

export function parseStockBody(body: unknown): { sku: string; quantity: number } | string {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return 'body must be an object';
  const b = body as Record<string, unknown>;
  if (!isSku(b.sku)) return 'invalid sku';
  if (!isInt(b.quantity, 0, 1_000_000)) return 'quantity must be an integer 0 … 1000000';
  return { sku: b.sku, quantity: b.quantity };
}

/**
 * The order line of an OrderPlaced payload. A quantity outside 1 … 100 makes the event unusable
 * (acknowledged and ignored). A sku string that cannot be a SKU (§2) can never exist in stock, so
 * alt-b answers it like any other unknown SKU (StockRejected unknown_sku).
 */
export type OrderLine = { sku: string; quantity: number; skuValid: boolean };

export function parseOrderLine(payload: Record<string, unknown>): OrderLine | null {
  if (typeof payload.sku !== 'string' || payload.sku === '' || !isInt(payload.quantity, 1, 100)) return null;
  return { sku: payload.sku, quantity: payload.quantity, skuValid: SKU_RE.test(payload.sku) };
}

export interface ParsedEvent {
  type: string;
  orderId: string;
  payload: Record<string, unknown>;
}

/** Envelope fields this service needs, or null when the body is unusable (acknowledged, ignored). */
export function parseEvent(body: unknown): ParsedEvent | null {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return null;
  const b = body as Record<string, unknown>;
  if (typeof b.type !== 'string' || typeof b.event_id !== 'string') return null;
  const payload =
    typeof b.payload === 'object' && b.payload !== null && !Array.isArray(b.payload)
      ? (b.payload as Record<string, unknown>)
      : {};
  const orderId =
    typeof payload.order_id === 'string' && payload.order_id !== ''
      ? payload.order_id
      : typeof b.key === 'string' && b.key !== ''
        ? b.key
        : null;
  if (orderId === null) return null;
  return { type: b.type, orderId, payload };
}

/** Private namespace for reservation ids. */
export const RESERVATION_NAMESPACE = '3d2c1b0a-9f8e-4d7c-8b6a-5f4e3d2c1b0a';

/** Deterministic reservation id: the one reservation an order can ever have (REQ-INV-3). */
export function reservationIdFor(orderId: string): string {
  return uuidv5(`reservation:${orderId}`, RESERVATION_NAMESPACE);
}

export type HoldStatus = 'active' | 'committed' | 'released' | 'expired';

export type CommitAnswer =
  | { kind: 'commit' }
  | { kind: 'fail'; reason: 'reservation_expired' | 'reservation_released' }
  | { kind: 'none' };

/**
 * StockCommitRequested (REQ-INV-5). alt-b commits any reservation that is still `active`; one whose
 * expiry time has passed but that the expiry sweep has not reached yet is still active (REQ-INV-4
 * gives the sweep up to 2 s), so it commits. Commit and expiry both require `active` in a
 * conditional update, so they are mutually exclusive.
 */
export function answerCommit(status: HoldStatus): CommitAnswer {
  switch (status) {
    case 'active':
      return { kind: 'commit' };
    case 'expired':
      return { kind: 'fail', reason: 'reservation_expired' };
    case 'released':
      return { kind: 'fail', reason: 'reservation_released' };
    default:
      return { kind: 'none' };
  }
}
