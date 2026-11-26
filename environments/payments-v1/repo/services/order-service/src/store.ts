// All database access for order-service. Every state change is written together with its outbox
// event (and, for consumed events, the processed-event marker) in one transaction.

import { randomUUID } from 'node:crypto';
import type pg from 'pg';
import { withTransaction } from './db.js';
import { buildEnvelope, isConsumedEventType, type Envelope, type IncomingEvent } from './events.js';
import {
  applySaga,
  orderPlacedEvent,
  type CancelReason,
  type OrderState,
  type OutgoingEvent,
  type SagaInput,
  type SagaOrder,
} from './saga.js';
import { sameCreateRequest, type CreateOrderInput } from './validation.js';

export interface OrderRecord extends SagaOrder {
  customer_id: string;
  created_at: string;
  updated_at: string;
}

export type CreateResult =
  | { kind: 'created'; order: OrderRecord }
  | { kind: 'replayed'; order: OrderRecord }
  | { kind: 'key_conflict' };

export type CancelResult =
  | { kind: 'cancelled'; order: OrderRecord }
  | { kind: 'not_cancellable'; order: OrderRecord }
  | { kind: 'not_found' };

export type EventResult = 'applied' | 'ignored' | 'duplicate';

export interface OutboxRow {
  seq: string;
  attempts: number;
  envelope: Envelope;
}

const ORDER_COLUMNS = `order_id, customer_id, sku, quantity, amount_minor, currency, state,
  cancel_reason, reservation_id, payment_id, created_at, updated_at`;

function toIso(value: unknown): string {
  return value instanceof Date ? value.toISOString() : new Date(String(value)).toISOString();
}

function mapOrder(row: Record<string, unknown>): OrderRecord {
  return {
    order_id: row.order_id as string,
    customer_id: row.customer_id as string,
    sku: row.sku as string,
    quantity: Number(row.quantity),
    amount_minor: Number(row.amount_minor),
    currency: row.currency as string,
    state: row.state as OrderState,
    cancel_reason: (row.cancel_reason as CancelReason | null) ?? null,
    reservation_id: (row.reservation_id as string | null) ?? null,
    payment_id: (row.payment_id as string | null) ?? null,
    created_at: toIso(row.created_at),
    updated_at: toIso(row.updated_at),
  };
}

async function insertOutbox(
  client: pg.PoolClient,
  orderId: string,
  event: OutgoingEvent,
  now: Date,
): Promise<void> {
  const envelope = buildEnvelope(event.type, orderId, event.payload, now);
  // Each event type occurs at most once per order, so the deterministic event_id is unique.
  await client.query(
    `INSERT INTO outbox (event_id, order_id, type, envelope) VALUES ($1, $2, $3, $4)
     ON CONFLICT (event_id) DO NOTHING`,
    [envelope.event_id, orderId, envelope.type, JSON.stringify(envelope)],
  );
}

async function lockOrder(client: pg.PoolClient, orderId: string): Promise<OrderRecord | null> {
  const res = await client.query(
    `SELECT ${ORDER_COLUMNS} FROM orders WHERE order_id = $1 FOR UPDATE`,
    [orderId],
  );
  return res.rows.length === 0 ? null : mapOrder(res.rows[0]);
}

/** Runs the saga on a locked order and persists the outcome. Returns the new order or null. */
async function transition(
  client: pg.PoolClient,
  order: OrderRecord,
  input: SagaInput,
  now: Date,
): Promise<OrderRecord | null> {
  const outcome = applySaga(order, input);
  if (outcome === null) return null;
  const next = outcome.order;
  const res = await client.query(
    `UPDATE orders
        SET state = $2, cancel_reason = $3, reservation_id = $4, payment_id = $5, updated_at = $6
      WHERE order_id = $1
      RETURNING ${ORDER_COLUMNS}`,
    [order.order_id, next.state, next.cancel_reason, next.reservation_id, next.payment_id, now],
  );
  await insertOutbox(client, order.order_id, outcome.publish, now);
  return mapOrder(res.rows[0]);
}

export class OrderStore {
  constructor(private readonly pool: pg.Pool) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  async createOrder(
    input: CreateOrderInput,
    idempotencyKey: string | null,
    now: Date = new Date(),
  ): Promise<CreateResult> {
    return withTransaction(this.pool, async (client) => {
      const res = await client.query(
        `INSERT INTO orders (order_id, customer_id, sku, quantity, amount_minor, currency, state,
                             idempotency_key, created_at, updated_at)
         VALUES ($1, $2, $3, $4, $5, $6, 'PENDING', $7, $8, $8)
         ON CONFLICT (idempotency_key) DO NOTHING
         RETURNING ${ORDER_COLUMNS}`,
        [
          randomUUID(),
          input.customer_id,
          input.sku,
          input.quantity,
          input.amount_minor,
          input.currency,
          idempotencyKey,
          now,
        ],
      );
      if (res.rows.length === 0) {
        // The key was used before (possibly by a concurrent request that has now committed).
        const existing = await client.query(
          `SELECT ${ORDER_COLUMNS} FROM orders WHERE idempotency_key = $1`,
          [idempotencyKey],
        );
        const order = mapOrder(existing.rows[0]);
        return sameCreateRequest(order, input)
          ? { kind: 'replayed', order }
          : { kind: 'key_conflict' };
      }
      const order = mapOrder(res.rows[0]);
      await insertOutbox(client, order.order_id, orderPlacedEvent(order), now);
      return { kind: 'created', order };
    });
  }

  async getOrder(orderId: string): Promise<OrderRecord | null> {
    const res = await this.pool.query(`SELECT ${ORDER_COLUMNS} FROM orders WHERE order_id = $1`, [
      orderId,
    ]);
    return res.rows.length === 0 ? null : mapOrder(res.rows[0]);
  }

  async listOrders(): Promise<OrderRecord[]> {
    const res = await this.pool.query(
      `SELECT ${ORDER_COLUMNS} FROM orders ORDER BY created_at, order_id`,
    );
    return res.rows.map(mapOrder);
  }

  async cancelOrder(orderId: string, now: Date = new Date()): Promise<CancelResult> {
    return withTransaction(this.pool, async (client) => {
      const order = await lockOrder(client, orderId);
      if (order === null) return { kind: 'not_found' };
      const next = await transition(client, order, { kind: 'cancel' }, now);
      return next === null ? { kind: 'not_cancellable', order } : { kind: 'cancelled', order: next };
    });
  }

  /**
   * Processes one delivered event exactly once. The processed marker, the state change, and the
   * outbox event commit together; a duplicate event_id (even one delivered concurrently) finds the
   * marker and has no effect. The effect of an event is decided when it is first processed: an
   * event that matches no transition is recorded and stays ignored.
   */
  async applyEvent(event: IncomingEvent, now: Date = new Date()): Promise<EventResult> {
    return withTransaction(this.pool, async (client) => {
      const marker = await client.query(
        `INSERT INTO processed_events (event_id, type, order_id) VALUES ($1, $2, $3)
         ON CONFLICT (event_id) DO NOTHING RETURNING event_id`,
        [event.event_id, event.type, event.order_id],
      );
      if (marker.rows.length === 0) return 'duplicate';
      if (event.order_id === null || !isConsumedEventType(event.type)) return 'ignored';
      const order = await lockOrder(client, event.order_id);
      if (order === null) return 'ignored';
      const input: SagaInput = { kind: 'event', type: event.type, payload: event.payload };
      const next = await transition(client, order, input, now);
      return next === null ? 'ignored' : 'applied';
    });
  }

  async pendingOutboxCount(): Promise<number> {
    const res = await this.pool.query(
      'SELECT count(*)::int AS n FROM outbox WHERE published_at IS NULL',
    );
    return res.rows[0].n as number;
  }

  /**
   * Unpublished outbox rows that are due, at most one per order: the oldest unpublished event of
   * each order, so that events for one order are published in the order they were committed.
   */
  async duePublishable(limit: number): Promise<OutboxRow[]> {
    const res = await this.pool.query(
      `SELECT o.seq::text AS seq, o.attempts, o.envelope
         FROM outbox o
        WHERE o.published_at IS NULL
          AND o.next_attempt_at <= now()
          AND NOT EXISTS (
                SELECT 1 FROM outbox p
                 WHERE p.order_id = o.order_id AND p.published_at IS NULL AND p.seq < o.seq)
        ORDER BY o.seq
        LIMIT $1`,
      [limit],
    );
    return res.rows.map((r) => ({
      seq: r.seq as string,
      attempts: Number(r.attempts),
      envelope: r.envelope as Envelope,
    }));
  }

  async markPublished(seq: string): Promise<void> {
    await this.pool.query('UPDATE outbox SET published_at = now() WHERE seq = $1', [seq]);
  }

  async markFailed(seq: string, delayMs: number, error: string): Promise<void> {
    await this.pool.query(
      `UPDATE outbox
          SET attempts = attempts + 1,
              next_attempt_at = now() + make_interval(secs => $2::double precision / 1000),
              last_error = $3
        WHERE seq = $1`,
      [seq, delayMs, error.slice(0, 500)],
    );
  }
}
