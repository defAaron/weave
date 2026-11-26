// Database access for payment-service (alt-a). Every transition is one conditional statement on the
// order's row (`WHERE phase = …`), so the driver, the deadline timer, and the event handlers
// serialize on the row lock and exactly one of two competing transitions wins. Outgoing events are
// written to the outbox in the same transaction as the transition that causes them.

import type pg from 'pg';
import { tx } from './db.js';
import { DEADLINE_PHASES, OPEN_PHASES, type FailReason, type Phase, type PaymentRow } from './machine.js';
import { enqueue } from './outbox.js';

export const PRODUCER = 'payment-service';

function toRow(r: Record<string, unknown>): PaymentRow {
  return {
    order_id: r.order_id as string,
    phase: r.phase as Phase,
    amount_minor: r.amount_minor === null ? null : Number(r.amount_minor),
    currency: (r.currency as string | null) ?? null,
    deadline_at: (r.deadline_at as Date | null) ?? null,
    cancelled: r.cancelled as boolean,
    failure: (r.failure as FailReason | null) ?? null,
    authorization_id: (r.authorization_id as string | null) ?? null,
    capture_id: (r.capture_id as string | null) ?? null,
  };
}

export class PaymentStore {
  constructor(private readonly pool: pg.Pool) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  async get(orderId: string): Promise<PaymentRow | null> {
    const res = await this.pool.query('SELECT * FROM payment_orders WHERE order_id = $1', [orderId]);
    return res.rows.length === 0 ? null : toRow(res.rows[0]);
  }

  /**
   * PaymentRequested. First receipt creates the payment and fixes its deadline (REQ-PAY-5). After a
   * tombstone the payment is recorded as abandoned and never authorizes (REQ-PAY-7). Duplicates
   * change nothing (REQ-PAY-6).
   */
  async receiveRequest(
    orderId: string,
    amount: number,
    currency: string,
    deadlineMs: number,
    now: Date,
  ): Promise<'started' | 'abandoned' | 'duplicate'> {
    const res = await this.pool.query(
      `INSERT INTO payment_orders (order_id, phase, amount_minor, currency, first_received_at, deadline_at, updated_at)
       VALUES ($1, 'new', $2, $3, $4, $5, $4)
       ON CONFLICT (order_id) DO UPDATE
         SET phase = 'abandoned', amount_minor = EXCLUDED.amount_minor, currency = EXCLUDED.currency,
             first_received_at = EXCLUDED.first_received_at, deadline_at = EXCLUDED.deadline_at,
             updated_at = EXCLUDED.updated_at
         WHERE payment_orders.phase = 'tombstone'
       RETURNING phase`,
      [orderId, amount, currency, now, new Date(now.getTime() + deadlineMs)],
    );
    if (res.rows.length === 0) return 'duplicate';
    return res.rows[0].phase === 'new' ? 'started' : 'abandoned';
  }

  /** OrderCancelled. Returns the phase afterwards (null if the cancellation was already known). */
  async receiveCancel(orderId: string, now: Date): Promise<Phase | null> {
    const res = await this.pool.query(
      `INSERT INTO payment_orders (order_id, phase, cancelled, updated_at) VALUES ($1, 'tombstone', true, $2)
       ON CONFLICT (order_id) DO UPDATE
         SET cancelled = true, updated_at = EXCLUDED.updated_at,
             phase = CASE payment_orders.phase
                       WHEN 'new' THEN 'abandoned'
                       WHEN 'authorized' THEN 'voiding'
                       WHEN 'captured' THEN 'refunding'
                       ELSE payment_orders.phase END
         WHERE NOT payment_orders.cancelled
       RETURNING phase`,
      [orderId, now],
    );
    return res.rows.length === 0 ? null : (res.rows[0].phase as Phase);
  }

  /** new → authorizing (persisted before the first authorize request is sent). */
  async beginAuthorize(orderId: string, now: Date): Promise<boolean> {
    const res = await this.pool.query(
      `UPDATE payment_orders SET phase = 'authorizing', updated_at = $2
        WHERE order_id = $1 AND phase = 'new' AND NOT cancelled AND deadline_at > $2`,
      [orderId, now],
    );
    return (res.rowCount ?? 0) > 0;
  }

  async authorized(orderId: string, authorizationId: string, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payment_orders
          SET authorization_id = $2, updated_at = $3,
              phase = CASE WHEN cancelled OR failure IS NOT NULL THEN 'voiding' ELSE 'authorized' END
        WHERE order_id = $1 AND phase = 'authorizing'`,
      [orderId, authorizationId, now],
    );
  }

  /** A definitive authorization refusal: 402 → declined, anything else → failed (gateway_error). */
  async authRefused(orderId: string, declined: boolean, now: Date): Promise<boolean> {
    const reason: FailReason = declined ? 'declined' : 'gateway_error';
    return this.failWith(orderId, 'authorizing', declined ? 'declined' : 'failed', reason, now);
  }

  /** A definitive capture refusal: fail (gateway_error) and void the authorization. */
  async captureRefused(orderId: string, now: Date): Promise<boolean> {
    return this.failWith(orderId, 'capturing', 'voiding', 'gateway_error', now);
  }

  /**
   * Moves `from` → `to` and records the failure. PaymentFailed is published for the first decided
   * failure; alt-a publishes it even if the order was cancelled meanwhile (order-service ignores it).
   */
  private async failWith(orderId: string, from: Phase, to: Phase, reason: FailReason, now: Date): Promise<boolean> {
    return tx(this.pool, async (c) => {
      const cur = await c.query('SELECT failure FROM payment_orders WHERE order_id = $1 AND phase = $2 FOR UPDATE', [
        orderId,
        from,
      ]);
      if (cur.rows.length === 0) return false;
      const first = cur.rows[0].failure === null;
      await c.query(
        `UPDATE payment_orders SET phase = $2, failure = coalesce(failure, $3), updated_at = $4 WHERE order_id = $1`,
        [orderId, to, reason, now],
      );
      if (first) await enqueue(c, PRODUCER, 'PaymentFailed', orderId, { reason }, now);
      return first;
    });
  }

  /** authorized → capturing, only strictly before the deadline and while nothing stops it (REQ-PAY-5). */
  async startCapture(orderId: string, now: Date): Promise<boolean> {
    const res = await this.pool.query(
      `UPDATE payment_orders SET phase = 'capturing', capture_started_at = $2, updated_at = $2
        WHERE order_id = $1 AND phase = 'authorized' AND NOT cancelled AND failure IS NULL AND deadline_at > $2`,
      [orderId, now],
    );
    return (res.rowCount ?? 0) > 0;
  }

  /** authorized → voiding when it must not be captured (defensive; transitions normally do this). */
  async voidInstead(orderId: string, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payment_orders SET phase = 'voiding', updated_at = $2
        WHERE order_id = $1 AND phase = 'authorized' AND (cancelled OR failure IS NOT NULL)`,
      [orderId, now],
    );
  }

  /**
   * The capture succeeded: publish PaymentCaptured (REQ-PAY-4), also when the order was cancelled
   * meanwhile (order-service ignores it), and refund if cancelled (REQ-PAY-7).
   */
  async captured(orderId: string, captureId: string, now: Date): Promise<boolean> {
    return tx(this.pool, async (c) => {
      const res = await c.query(
        `UPDATE payment_orders
            SET capture_id = $2, updated_at = $3,
                phase = CASE WHEN cancelled THEN 'refunding' ELSE 'captured' END
          WHERE order_id = $1 AND phase = 'capturing'
          RETURNING amount_minor, currency`,
        [orderId, captureId, now],
      );
      if (res.rows.length === 0) return false;
      await enqueue(c, PRODUCER, 'PaymentCaptured', orderId, {
        payment_id: captureId,
        amount_minor: Number(res.rows[0].amount_minor),
        currency: res.rows[0].currency,
      }, now);
      return true;
    });
  }

  /**
   * The deadline passed before a capture was started: publish PaymentFailed (deadline_exceeded) and
   * void any authorization (an in-flight one is voided once it resolves). Not applied after a
   * cancellation, which already leads to compensation.
   */
  async failDeadline(orderId: string, now: Date): Promise<boolean> {
    return tx(this.pool, async (c) => {
      const res = await c.query(
        `UPDATE payment_orders
            SET failure = 'deadline_exceeded', updated_at = $2,
                phase = CASE phase WHEN 'new' THEN 'failed' WHEN 'authorized' THEN 'voiding' ELSE phase END
          WHERE order_id = $1 AND phase = ANY($3::text[]) AND NOT cancelled AND failure IS NULL
            AND deadline_at <= $2
          RETURNING order_id`,
        [orderId, now, DEADLINE_PHASES],
      );
      if (res.rows.length === 0) return false;
      await enqueue(c, PRODUCER, 'PaymentFailed', orderId, { reason: 'deadline_exceeded' }, now);
      return true;
    });
  }

  async voidResult(orderId: string, ok: boolean, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payment_orders SET phase = $2, updated_at = $3 WHERE order_id = $1 AND phase = 'voiding'`,
      [orderId, ok ? 'voided' : 'void_error', now],
    );
  }

  async refundResult(orderId: string, refundId: string | null, ok: boolean, now: Date): Promise<void> {
    await this.pool.query(
      `UPDATE payment_orders SET phase = $2, refund_id = $3, updated_at = $4
        WHERE order_id = $1 AND phase = 'refunding'`,
      [orderId, ok ? 'refunded' : 'refund_error', refundId, now],
    );
  }

  async openOrders(): Promise<string[]> {
    const res = await this.pool.query('SELECT order_id FROM payment_orders WHERE phase = ANY($1::text[])', [
      OPEN_PHASES,
    ]);
    return res.rows.map((r) => r.order_id as string);
  }

  /** Payments whose deadline can still fail them, with the deadline. */
  async deadlineCandidates(): Promise<{ orderId: string; deadline: Date }[]> {
    const res = await this.pool.query(
      `SELECT order_id, deadline_at FROM payment_orders
        WHERE phase = ANY($1::text[]) AND NOT cancelled AND failure IS NULL`,
      [DEADLINE_PHASES],
    );
    return res.rows.map((r) => ({ orderId: r.order_id as string, deadline: r.deadline_at as Date }));
  }
}
