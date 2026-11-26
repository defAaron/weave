// The payment state machine as pure functions (no I/O). The worker loads a payment row, asks
// nextAction() what to do, performs at most one gateway call, and records the result with a
// conditional update; the row is re-read before every step, so a restart resumes from whatever was
// last committed (REQ-GEN-5).
//
// Row fields (all persisted):
//   auth_state     none | attempted (a request may have been sent; result unknown)
//                  | authorized | declined (402) | error (other definitive failure)
//   capture_state  none | started (capture_started_at set; REQ-PAY-5 "started") | captured | error
//   void_state     none | done | error        refund_state  none | done | error
//   outcome        null | captured | failed   (the event published to order-service, if any)
//   cancel_requested: OrderCancelled was received (possibly before PaymentRequested: tombstone)

export type AuthState = 'none' | 'attempted' | 'authorized' | 'declined' | 'error';
export type CaptureState = 'none' | 'started' | 'captured' | 'error';
export type CompState = 'none' | 'done' | 'error';
export type Outcome = 'captured' | 'failed' | null;
export type FailReason = 'declined' | 'deadline_exceeded' | 'gateway_error';
export type PaymentStatus = 'pending' | 'captured' | 'failed' | 'voided' | 'refunded';

export interface PaymentRow {
  order_id: string;
  requested: boolean;
  amount_minor: number | null;
  currency: string | null;
  received_at: Date | null;
  deadline_at: Date | null;
  cancel_requested: boolean;
  auth_state: AuthState;
  authorization_id: string | null;
  capture_state: CaptureState;
  capture_started_at: Date | null;
  capture_id: string | null;
  void_state: CompState;
  refund_state: CompState;
  refund_id: string | null;
  outcome: Outcome;
  fail_reason: FailReason | null;
  version: number;
}

export type Action =
  | 'authorize'
  | 'start_capture'
  | 'capture'
  | 'void'
  | 'refund'
  | 'fail_deadline'
  | 'done';

function deadlinePassed(row: PaymentRow, now: Date): boolean {
  return row.deadline_at !== null && now.getTime() >= row.deadline_at.getTime();
}

/** The single next step for a payment. 'done' means nothing is left to do. */
export function nextAction(row: PaymentRow, now: Date): Action {
  if (!row.requested) return 'done'; // tombstone only: OrderCancelled before PaymentRequested

  // A started capture is always followed to a definitive result (REQ-PAY-2, REQ-PAY-5).
  if (row.capture_state === 'started') return 'capture';
  if (row.capture_state === 'captured') {
    // Cancelled after (or while) capturing: refund exactly once (REQ-PAY-7).
    return row.cancel_requested && row.refund_state === 'none' ? 'refund' : 'done';
  }

  switch (row.auth_state) {
    case 'none':
      // Cancelled before anything was sent: never authorize (REQ-PAY-7).
      if (row.cancel_requested || row.outcome !== null) return 'done';
      return deadlinePassed(row, now) ? 'fail_deadline' : 'authorize';
    case 'attempted':
      // An authorization may exist: resolve it with the same key even if cancelled or past the
      // deadline, so it can be voided afterwards. Publish the deadline failure first.
      if (row.outcome === null && !row.cancel_requested && deadlinePassed(row, now)) return 'fail_deadline';
      return 'authorize';
    case 'declined':
    case 'error':
      return 'done';
    case 'authorized':
      if (row.capture_state === 'error' || row.cancel_requested || row.outcome === 'failed') {
        return row.void_state === 'none' ? 'void' : 'done';
      }
      // Never start a capture after the deadline (REQ-PAY-5).
      return deadlinePassed(row, now) ? 'fail_deadline' : 'start_capture';
  }
}

/** Status reported by GET /payments/:order_id (§6.1). */
export function paymentStatus(row: PaymentRow): PaymentStatus {
  if (row.refund_state === 'done') return 'refunded';
  if (row.capture_state === 'captured') return 'captured';
  if (row.outcome === 'failed') return 'failed';
  if (row.cancel_requested) {
    if (row.auth_state === 'none') return 'voided'; // nothing was ever authorized
    if (row.auth_state === 'authorized' && row.void_state !== 'none') return 'voided';
  }
  return 'pending';
}

/** Validation of a PaymentRequested payload (§2). */
export function paymentRequestLine(
  payload: Record<string, unknown>,
): { amount_minor: number; currency: string } | null {
  const { amount_minor, currency } = payload;
  if (
    typeof amount_minor !== 'number' ||
    !Number.isInteger(amount_minor) ||
    amount_minor < 1 ||
    amount_minor > 1_000_000_000
  ) {
    return null;
  }
  if (typeof currency !== 'string' || !/^[A-Z]{3}$/.test(currency)) return null;
  return { amount_minor, currency };
}

/** Stable Idempotency-Key per order and operation (REQ-PAY-1). */
export function idempotencyKey(orderId: string, op: 'authorize' | 'capture' | 'void' | 'refund'): string {
  return `payment-service:${orderId}:${op}`;
}

/** Delay before retrying an uncertain gateway call (REQ-PAY-2). */
export function gatewayRetryDelayMs(failures: number, timedOut: boolean): number {
  if (timedOut) return 10; // the attempt already waited GATEWAY_TIMEOUT_MS
  const exp = Math.min(Math.max(failures - 1, 0), 10);
  return Math.min(50 * 2 ** exp, 1000);
}
