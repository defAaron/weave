// All database access for payment-service. Every transition is a conditional update (or runs
// under SELECT … FOR UPDATE) that re-checks the state it depends on, so concurrent steps (worker,
// deadline sweeper, cancellation) serialize on the row and cannot both win. Outgoing events are
// written to the outbox in the same transaction as the transition that causes them.

import type pg from 'pg';
import { withTransaction } from './db.js';
import type { FailReason, PaymentRow } from './machine.js';
import { enqueue } from './outbox.js';

export const PRODUCER = 'payment-service';

const COLUMNS = `order_id, requested, amount_minor, currency, received_at, deadline_at, cancel_requested,
  auth_state, authorization_id, capture_state, capture_started_at, capture_id, void_state,
  refund_state, refund_id, outcome, fail_reason, version`;

function mapRow(r: Record<string, unknown>): PaymentRow {
  return {
    order_id: r.order_id as string,
    requested: r.requested as boolean,
    amount_minor: r.amount_minor === null ? null : Number(r.amount_minor),
    currency: (r.currency as string | null) ?? null,
    received_at: (r.received_at as Date | null) ?? null,
    deadline_at: (r.deadline_at as Date | null) ?? null,
    cancel_requested: r.cancel_requested as boolean,
    auth_state: r.auth_state as PaymentRow['auth_state'],
    authorization_id: (r.authorization_id as string | null) ?? null,
    capture_state: r.capture_state as PaymentRow['capture_state'],
    capture_started_at: (r.capture_started_at as Date | null) ?? null,
    capture_id: (r.capture_id as string | null) ?? null,
    void_state: r.void_state as PaymentRow['void_state'],
    refund_state: r.refund_state as PaymentRow['refund_state'],
    refund_id: (r.refund_id as string | null) ?? null,
    outcome: (r.outcome as PaymentRow['outcome']) ?? null,
    fail_reason: (r.fail_reason as FailReason | null) ?? null,
    version: Number(r.version),
  };
}

async function publishFailed(client: pg.PoolClient, orderId: string, reason: FailReason, now: Date) {
  await enqueue(client, PRODUCER, 'PaymentFailed', orderId, { reason }, now);
}

export class PaymentStore {
  constructor(private readonly pool: pg.Pool) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  async get(orderId: string): Promise<PaymentRow | null> {
    const res = await this.pool.query(`SELECT ${COLUMNS} FROM payments WHERE order_id = $1`, [orderId]);
    return res.rows.length === 0 ? null : mapRow(res.rows[0]);
  }

  async recordInbox(eventId: string, type: string, orderId: string): Promise<void> {
    await this.pool.query(
      `INSERT INTO inbox (event_id, type, order_id) VALUES ($1, $2, $3) ON CONFLICT (event_id) DO NOTHING`,
      [eventId, type, orderId],
    );
  }

  /**
   * First receipt of PaymentRequested starts the payment and fixes its deadline (REQ-PAY-5).
   * Duplicates change nothing (REQ-PAY-6). Upgrading a tombstone records the request but the
   * cancellation flag keeps it from ever authorizing. Returns true if this was the first receipt.
   */
  async receivePaymentRequested(
    orderId: string,
    amountMinor: number,
    currency: string,
    deadlineMs: number,
    now: Date,
  ): Promise<boolean> {
    const deadline = new Date(now.getTime() + deadlineMs);
    const res = await this.pool.query(
      `INSERT INTO payments (order_id, requested, amount_minor, currency, received_at, deadline_at,
                             created_at, updated_at)
       VALUES ($1, true, $2, $3, $4, $5, $4, $4)
       ON CONFLICT (order_id) DO UPDATE
         SET requested = true, amount_minor = EXCLUDED.amount_minor, currency = EXCLUDED.currency,
             received_at = EXCLUDED.received_at, deadline_at = EXCLUDED.deadline_at, done = false,
             version = payments.version + 1, updated_at = EXCLUDED.updated_at
         WHERE payments.requested = false
       RETURNING order_id`,
      [orderId, amountMinor, currency, now, deadline],
    );
    return (res.rowCount ?? 0) > 0;
  }

  /**
   * Records OrderCancelled (REQ-PAY-7). Creates a tombstone if PaymentRequested has not arrived.
   * Returns true if a requested payment has new work (compensation) to do.
   */
  async receiveCancel(orderId: string, now: Date): Promise<boolean> {
    const res = await this.pool.query(
      `INSERT INTO payments (order_id, requested, cancel_requested, created_at, updated_at)
       VALUES ($1, false, true, $2, $2)
       ON CONFLICT (order_id) DO UPDATE
         SET cancel_requested = true, done = false, version = payments.version + 1,
             updated_at = EXCLUDED.updated_at
         WHERE payments.cancel_requested = false
       RETURNING requested`,
      [orderId, now],
    );
    return res.rows.length > 0 && res.rows[0].requested === true;
  }

  /** Persists that an authorization request may be sent (before sending it). */
  async markAuthAttempted(orderId: string, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payments SET auth_state = 'attempted', version = version + 1, updated_at = $2
        WHERE order_id = $1 AND auth_state = 'none'`,
      [orderId, now],
    );
  }

  async recordAuthorized(orderId: string, authorizationId: string, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payments SET auth_state = 'authorized', authorization_id = $2, version = version + 1,
              updated_at = $3
        WHERE order_id = $1 AND auth_state = 'attempted'`,
      [orderId, authorizationId, now],
    );
  }

  /**
   * A definitive authorization failure: declined (402) or another definitive error. Publishes
   * PaymentFailed unless an outcome was already published or the order was cancelled.
   */
  async recordAuthFailed(orderId: string, kind: 'declined' | 'error', now: Date): Promise<boolean> {
    const reason: FailReason = kind === 'declined' ? 'declined' : 'gateway_error';
    return withTransaction(this.pool, async (client) => {
      const res = await client.query(
        `SELECT outcome, cancel_requested FROM payments WHERE order_id = $1 AND auth_state = 'attempted' FOR UPDATE`,
        [orderId],
      );
      if (res.rows.length === 0) return false;
      const { outcome, cancel_requested } = res.rows[0];
      const publish = outcome === null && !cancel_requested;
      await client.query(
        `UPDATE payments
            SET auth_state = $2, outcome = COALESCE(outcome, 'failed'),
                fail_reason = COALESCE(fail_reason, $3), version = version + 1, updated_at = $4
          WHERE order_id = $1`,
        [orderId, kind, reason, now],
      );
      if (publish) await publishFailed(client, orderId, reason, now);
      return publish;
    });
  }

  /**
   * Starts the capture: allowed only while authorized, not cancelled, no outcome published, and
   * strictly before the deadline (REQ-PAY-5). Mutually exclusive with failDeadline() and
   * receiveCancel() through the row lock taken by UPDATE. Returns true if the capture may be sent.
   */
  async startCapture(orderId: string, now: Date): Promise<boolean> {
    const res = await this.pool.query(
      `UPDATE payments SET capture_state = 'started', capture_started_at = $2, version = version + 1,
              updated_at = $2
        WHERE order_id = $1 AND auth_state = 'authorized' AND capture_state = 'none'
          AND NOT cancel_requested AND outcome IS NULL AND deadline_at > $2`,
      [orderId, now],
    );
    return (res.rowCount ?? 0) > 0;
  }

  /** A successful capture. Publishes PaymentCaptured unless the order was cancelled meanwhile. */
  async recordCaptured(orderId: string, captureId: string, now: Date): Promise<boolean> {
    return withTransaction(this.pool, async (client) => {
      const res = await client.query(
        `SELECT outcome, cancel_requested, amount_minor, currency FROM payments
          WHERE order_id = $1 AND capture_state = 'started' FOR UPDATE`,
        [orderId],
      );
      if (res.rows.length === 0) return false;
      const row = res.rows[0];
      const publish = row.outcome === null && !row.cancel_requested;
      await client.query(
        `UPDATE payments
            SET capture_state = 'captured', capture_id = $2,
                outcome = CASE WHEN $3::boolean THEN 'captured' ELSE outcome END,
                version = version + 1, updated_at = $4
          WHERE order_id = $1`,
        [orderId, captureId, publish, now],
      );
      if (publish) {
        await enqueue(client, PRODUCER, 'PaymentCaptured', orderId, {
          payment_id: captureId,
          amount_minor: Number(row.amount_minor),
          currency: row.currency,
        }, now);
      }
      return publish;
    });
  }

  /** A definitive capture failure (409 or another definitive error): fail, then void. */
  async recordCaptureFailed(orderId: string, now: Date): Promise<boolean> {
    return withTransaction(this.pool, async (client) => {
      const res = await client.query(
        `SELECT outcome, cancel_requested FROM payments WHERE order_id = $1 AND capture_state = 'started' FOR UPDATE`,
        [orderId],
      );
      if (res.rows.length === 0) return false;
      const publish = res.rows[0].outcome === null && !res.rows[0].cancel_requested;
      await client.query(
        `UPDATE payments
            SET capture_state = 'error', outcome = COALESCE(outcome, 'failed'),
                fail_reason = COALESCE(fail_reason, 'gateway_error'), version = version + 1, updated_at = $2
          WHERE order_id = $1`,
        [orderId, now],
      );
      if (publish) await publishFailed(client, orderId, 'gateway_error', now);
      return publish;
    });
  }

  /**
   * Fails every payment whose deadline passed before a capture was started (REQ-PAY-5) and
   * publishes PaymentFailed (deadline_exceeded). The authorization, if any, is voided by the worker
   * afterwards. Optionally restricted to one order. Returns the affected order ids.
   */
  async failDeadline(now: Date, orderId?: string): Promise<string[]> {
    return withTransaction(this.pool, async (client) => {
      const res = await client.query(
        `UPDATE payments
            SET outcome = 'failed', fail_reason = 'deadline_exceeded', version = version + 1, updated_at = $1
          WHERE requested AND outcome IS NULL AND capture_state = 'none' AND NOT cancel_requested
            AND deadline_at <= $1 AND ($2::text IS NULL OR order_id = $2)
          RETURNING order_id`,
        [now, orderId ?? null],
      );
      const ids = res.rows.map((r) => r.order_id as string);
      for (const id of ids) await publishFailed(client, id, 'deadline_exceeded', now);
      return ids;
    });
  }

  async recordVoid(orderId: string, state: 'done' | 'error', now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payments SET void_state = $2, version = version + 1, updated_at = $3
        WHERE order_id = $1 AND void_state = 'none'`,
      [orderId, state, now],
    );
  }

  async recordRefund(orderId: string, state: 'done' | 'error', refundId: string | null, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payments SET refund_state = $2, refund_id = $3, version = version + 1, updated_at = $4
        WHERE order_id = $1 AND refund_state = 'none'`,
      [orderId, state, refundId, now],
    );
  }

  /** Marks a payment settled, only if nothing changed since it was read at `version`. */
  async markDone(orderId: string, version: number): Promise<boolean> {
    const res = await this.pool.query(
      `UPDATE payments SET done = true WHERE order_id = $1 AND version = $2`,
      [orderId, version],
    );
    return (res.rowCount ?? 0) > 0;
  }

  /** Requested payments with work left (resumed at startup and by the periodic scan). */
  async openPayments(): Promise<string[]> {
    const res = await this.pool.query(`SELECT order_id FROM payments WHERE requested AND NOT done`);
    return res.rows.map((r) => r.order_id as string);
  }
}
