// Pure rules of payment-service (alt-a): phases, reported status, idempotency keys, retry delays.

import { v5 as uuidv5 } from 'uuid';

export type Phase =
  | 'tombstone'
  | 'abandoned'
  | 'new'
  | 'authorizing'
  | 'authorized'
  | 'capturing'
  | 'captured'
  | 'refunding'
  | 'refunded'
  | 'voiding'
  | 'voided'
  | 'declined'
  | 'failed'
  | 'void_error'
  | 'refund_error';

export type FailReason = 'declined' | 'deadline_exceeded' | 'gateway_error';
export type Status = 'pending' | 'captured' | 'failed' | 'voided' | 'refunded';

/** Phases a driver still has to work on. */
export const OPEN_PHASES: readonly Phase[] = ['new', 'authorizing', 'authorized', 'capturing', 'voiding', 'refunding'];

/** Phases in which the deadline can still fail the payment (no capture started yet). */
export const DEADLINE_PHASES: readonly Phase[] = ['new', 'authorizing', 'authorized'];

export interface PaymentRow {
  order_id: string;
  phase: Phase;
  amount_minor: number | null;
  currency: string | null;
  deadline_at: Date | null;
  cancelled: boolean;
  failure: FailReason | null;
  authorization_id: string | null;
  capture_id: string | null;
}

/**
 * GET /payments status (§6.1), alt-a bookkeeping: the status describes where the money is.
 * refunded / captured / voided follow the gateway; `failed` means the payment ended without any
 * authorization left in the gateway (declined, gateway error, deadline before an authorization,
 * or cancelled before anything was authorized). Everything still in progress is `pending`.
 */
export function statusOf(phase: Phase): Status {
  switch (phase) {
    case 'refunded':
      return 'refunded';
    case 'captured':
    case 'refunding':
    case 'refund_error':
      return 'captured';
    case 'voided':
      return 'voided';
    case 'abandoned':
    case 'declined':
    case 'failed':
    case 'void_error':
      return 'failed';
    default:
      return 'pending';
  }
}

/** Private namespace for gateway idempotency keys (any fixed UUID works). */
export const KEY_NAMESPACE = 'b4a3c1d2-7e6f-4a5b-9c8d-0e1f2a3b4c5d';

export type GatewayOp = 'authorize' | 'capture' | 'void' | 'refund';

/** Stable Idempotency-Key per (order, operation): a UUIDv5, identical across retries and restarts. */
export function gatewayKey(orderId: string, op: GatewayOp): string {
  return uuidv5(`${op}/${orderId}`, KEY_NAMESPACE);
}

/** Delay before retrying an uncertain gateway call: none after a timeout, else 100 ms steps to 600 ms. */
export function retryDelayMs(failures: number, timedOut: boolean): number {
  if (timedOut) return 0;
  return Math.min(100 * Math.max(1, failures), 600);
}

/** amount_minor / currency of a PaymentRequested payload, or null if invalid (§2). */
export function requestedAmount(payload: Record<string, unknown>): { amount: number; currency: string } | null {
  const a = payload.amount_minor;
  const c = payload.currency;
  if (typeof a !== 'number' || !Number.isSafeInteger(a) || a < 1 || a > 1_000_000_000) return null;
  if (typeof c !== 'string' || !/^[A-Z]{3}$/.test(c)) return null;
  return { amount: a, currency: c };
}
