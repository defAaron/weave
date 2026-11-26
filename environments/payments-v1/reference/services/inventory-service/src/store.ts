// All database access for inventory-service. Every state change commits together with its outbox
// event. Lock order is always reservation row, then stock row, so transactions cannot deadlock.
//
// Idempotency is state-based: each event type occurs at most once per order (REQ-EVT-2) and every
// handler is a function of the order's reservation row, so a duplicate delivery (even a late one,
// after later events) finds the state it already produced and changes nothing (REQ-EVT-6/7).

import { randomUUID } from 'node:crypto';
import type pg from 'pg';
import { withTransaction } from './db.js';
import { enqueue } from './outbox.js';
import { decideCommit, orderPlacedLine, type IncomingEvent, type ReservationState } from './rules.js';

export const PRODUCER = 'inventory-service';

export interface StockRecord {
  sku: string;
  available: number;
  reserved: number;
  sold: number;
}

export type HandleResult = 'applied' | 'duplicate' | 'ignored';

interface ReservationRow {
  order_id: string;
  reservation_id: string | null;
  sku: string | null;
  quantity: number | null;
  state: ReservationState;
  expires_at: Date | null;
}

function mapStock(row: Record<string, unknown>): StockRecord {
  return {
    sku: row.sku as string,
    available: Number(row.available),
    reserved: Number(row.reserved),
    sold: Number(row.sold),
  };
}

async function lockReservation(client: pg.PoolClient, orderId: string): Promise<ReservationRow | null> {
  const res = await client.query(
    `SELECT order_id, reservation_id, sku, quantity, state, expires_at
       FROM reservations WHERE order_id = $1 FOR UPDATE`,
    [orderId],
  );
  return res.rows.length === 0 ? null : (res.rows[0] as ReservationRow);
}

/** Moves quantity from reserved back to available and marks the reservation `state`. */
async function returnToAvailable(
  client: pg.PoolClient,
  r: ReservationRow,
  state: 'released' | 'expired',
  now: Date,
): Promise<void> {
  await client.query(`UPDATE reservations SET state = $2, updated_at = $3 WHERE order_id = $1`, [
    r.order_id,
    state,
    now,
  ]);
  await client.query(
    `UPDATE stock SET available = available + $2, reserved = reserved - $2, updated_at = $3
      WHERE sku = $1`,
    [r.sku, r.quantity, now],
  );
}

export class InventoryStore {
  constructor(
    private readonly pool: pg.Pool,
    private readonly reservationTtlMs: number,
  ) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  /**
   * POST /admin/stock: a new baseline (quantity available, 0 reserved, 0 sold). The contract uses it
   * only before orders exist for the SKU; should active reservations still exist, they are detached
   * (marked released without returning stock) so that they can never be returned twice.
   */
  async setStock(sku: string, quantity: number): Promise<StockRecord> {
    return withTransaction(this.pool, async (client) => {
      // Reservation rows first, then the stock row: the same lock order as every other transaction.
      await client.query(
        `UPDATE reservations SET state = 'released', reason = 'stock_reset', updated_at = now()
          WHERE sku = $1 AND state = 'active'`,
        [sku],
      );
      const res = await client.query(
        `INSERT INTO stock (sku, available, reserved, sold, initial) VALUES ($1, $2, 0, 0, $2)
         ON CONFLICT (sku) DO UPDATE
           SET available = EXCLUDED.available, reserved = 0, sold = 0, initial = EXCLUDED.initial,
               updated_at = now()
         RETURNING sku, available, reserved, sold`,
        [sku, quantity],
      );
      return mapStock(res.rows[0]);
    });
  }

  async getStock(sku: string): Promise<StockRecord | null> {
    const res = await this.pool.query('SELECT sku, available, reserved, sold FROM stock WHERE sku = $1', [sku]);
    return res.rows.length === 0 ? null : mapStock(res.rows[0]);
  }

  /** Dispatches a consumed event; the caller acknowledges only after this resolves (REQ-EVT-8). */
  async handle(event: IncomingEvent, now: Date = new Date()): Promise<HandleResult> {
    if (event.order_id === null) return 'ignored';
    const orderId = event.order_id;
    return withTransaction(this.pool, async (client) => {
      await client.query(
        `INSERT INTO inbox (event_id, type, order_id) VALUES ($1, $2, $3) ON CONFLICT (event_id) DO NOTHING`,
        [event.event_id, event.type, orderId],
      );
      switch (event.type) {
        case 'OrderPlaced':
          return this.onOrderPlaced(client, orderId, event.payload, now);
        case 'StockCommitRequested':
          return this.onCommitRequested(client, orderId, event.payload, now);
        case 'OrderCancelled':
          return this.onOrderCancelled(client, orderId, now);
        default:
          return 'ignored';
      }
    });
  }

  /** REQ-INV-1, REQ-INV-2, REQ-INV-3, and the cancel-before-place tombstone of REQ-INV-6. */
  private async onOrderPlaced(
    client: pg.PoolClient,
    orderId: string,
    payload: Record<string, unknown>,
    now: Date,
  ): Promise<HandleResult> {
    const line = orderPlacedLine(payload);
    if (line === null) return 'ignored';
    // Claim the order. A concurrent duplicate blocks on the primary key until this transaction
    // ends and then finds the row; a tombstone (cancelled first) also makes this a no-op.
    const claim = await client.query(
      `INSERT INTO reservations (order_id, sku, quantity, state, created_at, updated_at)
       VALUES ($1, $2, $3, 'claiming', $4, $4)
       ON CONFLICT (order_id) DO NOTHING`,
      [orderId, line.sku, line.quantity, now],
    );
    if ((claim.rowCount ?? 0) === 0) return 'duplicate';

    // Atomic check-and-reserve: one conditional UPDATE, serialized by the stock row lock.
    const reserved = await client.query(
      `UPDATE stock SET available = available - $2, reserved = reserved + $2, updated_at = $3
        WHERE sku = $1 AND available >= $2
        RETURNING sku`,
      [line.sku, line.quantity, now],
    );
    if ((reserved.rowCount ?? 0) > 0) {
      const reservationId = randomUUID();
      const expiresAt = new Date(now.getTime() + this.reservationTtlMs);
      await client.query(
        `UPDATE reservations SET state = 'active', reservation_id = $2, expires_at = $3 WHERE order_id = $1`,
        [orderId, reservationId, expiresAt],
      );
      await enqueue(client, PRODUCER, 'StockReserved', orderId, {
        reservation_id: reservationId,
        sku: line.sku,
        quantity: line.quantity,
        expires_at: expiresAt.toISOString(),
      }, now);
      return 'applied';
    }

    const known = await client.query('SELECT 1 FROM stock WHERE sku = $1', [line.sku]);
    const reason = known.rows.length === 0 ? 'unknown_sku' : 'insufficient_stock';
    await client.query(`UPDATE reservations SET state = 'rejected', reason = $2 WHERE order_id = $1`, [
      orderId,
      reason,
    ]);
    await enqueue(client, PRODUCER, 'StockRejected', orderId, {
      sku: line.sku,
      quantity: line.quantity,
      reason,
    }, now);
    return 'applied';
  }

  /** REQ-INV-5. */
  private async onCommitRequested(
    client: pg.PoolClient,
    orderId: string,
    payload: Record<string, unknown>,
    now: Date,
  ): Promise<HandleResult> {
    let r = await lockReservation(client, orderId);
    if (r === null && typeof payload.reservation_id === 'string') {
      const byId = await client.query('SELECT order_id FROM reservations WHERE reservation_id = $1', [
        payload.reservation_id,
      ]);
      if (byId.rows.length > 0) r = await lockReservation(client, byId.rows[0].order_id as string);
    }
    if (r === null) return 'ignored';

    const decision = decideCommit(r.state, r.expires_at, now);
    switch (decision.kind) {
      case 'commit':
        await client.query(`UPDATE reservations SET state = 'committed', updated_at = $2 WHERE order_id = $1`, [
          r.order_id,
          now,
        ]);
        await client.query(
          `UPDATE stock SET reserved = reserved - $2, sold = sold + $2, updated_at = $3 WHERE sku = $1`,
          [r.sku, r.quantity, now],
        );
        await enqueue(client, PRODUCER, 'StockCommitted', r.order_id, { reservation_id: r.reservation_id }, now);
        return 'applied';
      case 'expire_then_fail':
        await returnToAvailable(client, r, 'expired', now);
        await enqueue(client, PRODUCER, 'ReservationExpired', r.order_id, { reservation_id: r.reservation_id }, now);
        await enqueue(client, PRODUCER, 'StockCommitFailed', r.order_id, {
          reservation_id: r.reservation_id,
          reason: 'reservation_expired',
        }, now);
        return 'applied';
      case 'fail':
        // Inserting again is a no-op if this outcome was already published (duplicate request).
        await enqueue(client, PRODUCER, 'StockCommitFailed', r.order_id, {
          reservation_id: r.reservation_id,
          reason: decision.reason,
        }, now);
        return 'applied';
      case 'already_committed':
        return 'duplicate';
      case 'ignore':
        return 'ignored';
    }
  }

  /** REQ-INV-6. */
  private async onOrderCancelled(client: pg.PoolClient, orderId: string, now: Date): Promise<HandleResult> {
    const tomb = await client.query(
      `INSERT INTO reservations (order_id, state, created_at, updated_at) VALUES ($1, 'cancelled', $2, $2)
       ON CONFLICT (order_id) DO NOTHING`,
      [orderId, now],
    );
    if ((tomb.rowCount ?? 0) > 0) return 'applied';
    const r = await lockReservation(client, orderId);
    if (r === null || r.state !== 'active') return 'duplicate';
    await returnToAvailable(client, r, 'released', now);
    return 'applied';
  }

  /**
   * Expires every active reservation whose expiry time has passed (REQ-INV-4), at most `limit` per
   * call. Rows locked by a concurrent commit/cancel are skipped and picked up on the next sweep
   * (that transaction re-checks the state under the same lock). Returns the number expired.
   */
  async expireDue(now: Date = new Date(), limit = 200): Promise<number> {
    return withTransaction(this.pool, async (client) => {
      const res = await client.query(
        `WITH due AS (
           SELECT order_id FROM reservations
            WHERE state = 'active' AND expires_at <= $1
            ORDER BY expires_at
            LIMIT $2
            FOR UPDATE SKIP LOCKED
         ), exp AS (
           UPDATE reservations r SET state = 'expired', updated_at = $1
             FROM due WHERE r.order_id = due.order_id
           RETURNING r.order_id, r.reservation_id, r.sku, r.quantity
         ), agg AS (
           SELECT sku, sum(quantity)::int AS q FROM exp GROUP BY sku
         ), st AS (
           UPDATE stock s SET available = s.available + agg.q, reserved = s.reserved - agg.q, updated_at = $1
             FROM agg WHERE s.sku = agg.sku
           RETURNING s.sku
         )
         SELECT order_id, reservation_id FROM exp`,
        [now, limit],
      );
      for (const row of res.rows) {
        await enqueue(client, PRODUCER, 'ReservationExpired', row.order_id as string, {
          reservation_id: row.reservation_id,
        }, now);
      }
      return res.rows.length;
    });
  }
}
