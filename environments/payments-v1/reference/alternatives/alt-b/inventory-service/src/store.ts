// Database access for inventory-service (alt-b): optimistic concurrency.
//
// No explicit row locks (no SELECT … FOR UPDATE, no advisory locks):
// - Reserve reads the stock row and applies the decision with a compare-and-set on its `version`;
//   a lost race rolls the whole transaction back and reruns it (REQ-INV-2).
// - One decision per order comes from the order_claims primary key: the first OrderPlaced inserts
//   the claim, a concurrent or later duplicate hits the unique violation and changes nothing
//   (REQ-INV-3).
// - Reservation transitions are conditional updates `WHERE status = 'active'`, so commit, release,
//   and expiry are mutually exclusive (REQ-INV-5).
// Every state change commits together with its outbox event (REQ-EVT-9).

import type pg from 'pg';
import { optimistic, VersionConflict } from './db.js';
import { enqueue } from './outbox.js';
import { answerCommit, parseOrderLine, reservationIdFor, type HoldStatus } from './rules.js';

export const PRODUCER = 'inventory-service';

export interface StockView {
  sku: string;
  available: number;
  reserved: number;
  sold: number;
}

export type Handled = 'applied' | 'duplicate' | 'ignored';

function isUniqueViolation(err: unknown): boolean {
  return (err as { code?: string }).code === '23505';
}

export class InventoryStore {
  constructor(
    private readonly pool: pg.Pool,
    private readonly ttlMs: number,
  ) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  /** POST /admin/stock: a new baseline for the SKU (setup only, per §5.1). */
  async setStock(sku: string, quantity: number): Promise<StockView> {
    const res = await this.pool.query(
      `INSERT INTO sku_stock (sku, baseline, available, reserved, sold) VALUES ($1, $2, $2, 0, 0)
       ON CONFLICT (sku) DO UPDATE
         SET baseline = EXCLUDED.baseline, available = EXCLUDED.available, reserved = 0, sold = 0,
             version = sku_stock.version + 1, updated_at = now()
       RETURNING sku, available, reserved, sold`,
      [sku, quantity],
    );
    return view(res.rows[0]);
  }

  async getStock(sku: string): Promise<StockView | null> {
    const res = await this.pool.query('SELECT sku, available, reserved, sold FROM sku_stock WHERE sku = $1', [sku]);
    return res.rows.length === 0 ? null : view(res.rows[0]);
  }

  // ---- OrderPlaced (REQ-INV-1/2/3, REQ-INV-6) -------------------------------------------------

  async orderPlaced(orderId: string, payload: Record<string, unknown>, now: Date): Promise<Handled> {
    const line = parseOrderLine(payload);
    if (line === null) return 'ignored';
    try {
      return await optimistic<Handled>(this.pool, async (c) => {
        // Throws a unique violation if the order was already claimed (duplicate or cancel-first).
        await c.query(`INSERT INTO order_claims (order_id, outcome, claimed_at) VALUES ($1, 'deciding', $2)`, [
          orderId,
          now,
        ]);
        const cur = line.skuValid
          ? await c.query('SELECT available, version::text AS version FROM sku_stock WHERE sku = $1', [line.sku])
          : { rows: [] as Record<string, unknown>[] };
        if (cur.rows.length === 0 || Number(cur.rows[0].available) < line.quantity) {
          const reason = cur.rows.length === 0 ? 'unknown_sku' : 'insufficient_stock';
          await c.query(`UPDATE order_claims SET outcome = 'rejected' WHERE order_id = $1`, [orderId]);
          await enqueue(c, PRODUCER, 'StockRejected', orderId, { sku: line.sku, quantity: line.quantity, reason }, now);
          return 'applied';
        }
        const cas = await c.query(
          `UPDATE sku_stock
              SET available = available - $3, reserved = reserved + $3, version = version + 1, updated_at = $4
            WHERE sku = $1 AND version = $2::bigint`,
          [line.sku, cur.rows[0].version, line.quantity, now],
        );
        if ((cas.rowCount ?? 0) === 0) throw new VersionConflict();
        const reservationId = reservationIdFor(orderId);
        const expiresAt = new Date(now.getTime() + this.ttlMs);
        await c.query(
          `INSERT INTO holds (reservation_id, order_id, sku, quantity, status, expires_at)
           VALUES ($1, $2, $3, $4, 'active', $5)`,
          [reservationId, orderId, line.sku, line.quantity, expiresAt],
        );
        await c.query(`UPDATE order_claims SET outcome = 'reserved' WHERE order_id = $1`, [orderId]);
        await enqueue(c, PRODUCER, 'StockReserved', orderId, {
          reservation_id: reservationId,
          sku: line.sku,
          quantity: line.quantity,
          expires_at: expiresAt.toISOString(),
        }, now);
        return 'applied';
      });
    } catch (err) {
      if (!isUniqueViolation(err)) throw err;
      return this.orderPlacedAgain(orderId, line.sku, line.quantity, now);
    }
  }

  /**
   * OrderPlaced for an order that already has a claim. A duplicate changes nothing. If the order was
   * cancelled first, nothing is reserved (REQ-INV-6) and alt-b answers once with StockRejected, since
   * no stock can be reserved for it (the contract allows but does not require publishing nothing).
   */
  private async orderPlacedAgain(orderId: string, sku: string, quantity: number, now: Date): Promise<Handled> {
    return optimistic<Handled>(this.pool, async (c) => {
      const res = await c.query(
        `UPDATE order_claims SET outcome = 'cancelled_rejected'
          WHERE order_id = $1 AND outcome = 'cancelled_first' RETURNING order_id`,
        [orderId],
      );
      if (res.rows.length === 0) return 'duplicate';
      const known = await c.query('SELECT 1 FROM sku_stock WHERE sku = $1', [sku]);
      const reason = known.rows.length === 0 ? 'unknown_sku' : 'insufficient_stock';
      await enqueue(c, PRODUCER, 'StockRejected', orderId, { sku, quantity, reason }, now);
      return 'applied';
    });
  }

  // ---- StockCommitRequested (REQ-INV-5) -------------------------------------------------------

  async commitRequested(orderId: string, payload: Record<string, unknown>, now: Date): Promise<Handled> {
    return optimistic<Handled>(this.pool, async (c) => {
      let res = await c.query('SELECT reservation_id, order_id, sku, quantity, status FROM holds WHERE order_id = $1', [
        orderId,
      ]);
      if (res.rows.length === 0 && typeof payload.reservation_id === 'string') {
        res = await c.query(
          'SELECT reservation_id, order_id, sku, quantity, status FROM holds WHERE reservation_id = $1',
          [payload.reservation_id],
        );
      }
      if (res.rows.length === 0) return 'ignored';
      const h = res.rows[0];
      const answer = answerCommit(h.status as HoldStatus);
      if (answer.kind === 'none') return 'duplicate';
      if (answer.kind === 'fail') {
        await enqueue(c, PRODUCER, 'StockCommitFailed', h.order_id, {
          reservation_id: h.reservation_id,
          reason: answer.reason,
        }, now);
        return 'applied';
      }
      const upd = await c.query(
        `UPDATE holds SET status = 'committed', settled_at = $2 WHERE reservation_id = $1 AND status = 'active'`,
        [h.reservation_id, now],
      );
      if ((upd.rowCount ?? 0) === 0) throw new VersionConflict(); // lost to expiry or release: re-decide
      await c.query(
        `UPDATE sku_stock SET reserved = reserved - $2, sold = sold + $2, version = version + 1, updated_at = $3
          WHERE sku = $1`,
        [h.sku, h.quantity, now],
      );
      await enqueue(c, PRODUCER, 'StockCommitted', h.order_id, { reservation_id: h.reservation_id }, now);
      return 'applied';
    });
  }

  // ---- OrderCancelled (REQ-INV-6) ------------------------------------------------------------

  async orderCancelled(orderId: string, now: Date): Promise<Handled> {
    return optimistic<Handled>(this.pool, async (c) => {
      // Waits for a concurrent first OrderPlaced of the same order, then sees its outcome.
      const first = await c.query(
        `INSERT INTO order_claims (order_id, outcome, claimed_at) VALUES ($1, 'cancelled_first', $2)
         ON CONFLICT (order_id) DO NOTHING`,
        [orderId, now],
      );
      if ((first.rowCount ?? 0) > 0) return 'applied';
      const rel = await c.query(
        `UPDATE holds SET status = 'released', settled_at = $2 WHERE order_id = $1 AND status = 'active'
         RETURNING sku, quantity`,
        [orderId, now],
      );
      if (rel.rows.length === 0) return 'duplicate';
      await c.query(
        `UPDATE sku_stock SET available = available + $2, reserved = reserved - $2, version = version + 1,
                updated_at = $3
          WHERE sku = $1`,
        [rel.rows[0].sku, rel.rows[0].quantity, now],
      );
      return 'applied';
    });
  }

  // ---- Expiry (REQ-INV-4) --------------------------------------------------------------------

  /** Expires every due active hold (optionally of one SKU). Returns how many expired. */
  async expireDue(now: Date, sku?: string): Promise<number> {
    return optimistic<number>(this.pool, async (c) => {
      const res = await c.query(
        `UPDATE holds SET status = 'expired', settled_at = $1
          WHERE status = 'active' AND expires_at <= $1 AND ($2::text IS NULL OR sku = $2)
          RETURNING order_id, reservation_id, sku, quantity`,
        [now, sku ?? null],
      );
      if (res.rows.length === 0) return 0;
      const perSku = new Map<string, number>();
      for (const r of res.rows) perSku.set(r.sku as string, (perSku.get(r.sku as string) ?? 0) + Number(r.quantity));
      for (const [s, q] of [...perSku.entries()].sort(([a], [b]) => a.localeCompare(b))) {
        await c.query(
          `UPDATE sku_stock SET available = available + $2, reserved = reserved - $2, version = version + 1,
                  updated_at = $3
            WHERE sku = $1`,
          [s, q, now],
        );
      }
      for (const r of res.rows) {
        await enqueue(c, PRODUCER, 'ReservationExpired', r.order_id as string, { reservation_id: r.reservation_id }, now);
      }
      return res.rows.length;
    });
  }
}

function view(r: Record<string, unknown>): StockView {
  return { sku: r.sku as string, available: Number(r.available), reserved: Number(r.reserved), sold: Number(r.sold) };
}
