// PostgreSQL pool, schema, and transaction helper for payment-service (alt-a).

import pg from 'pg';
import { OUTBOX_SCHEMA_SQL } from './outbox.js';

const SCHEMA_LOCK = 'alt-a:payment-service:schema';

/**
 * payment_orders: one row per order, driven by a single `phase` column (see machine.ts):
 *   tombstone (OrderCancelled before PaymentRequested) | abandoned | new | authorizing | authorized
 *   | capturing | captured | refunding | refunded | voiding | voided | declined | failed
 *   | void_error | refund_error
 * `cancelled` records OrderCancelled; `failure` records the PaymentFailed reason once decided.
 */
export const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS payment_orders (
  order_id            text PRIMARY KEY,
  phase               text NOT NULL,
  amount_minor        bigint,
  currency            text,
  first_received_at   timestamptz,
  deadline_at         timestamptz,
  cancelled           boolean NOT NULL DEFAULT false,
  failure             text,
  authorization_id    text,
  capture_started_at  timestamptz,
  capture_id          text,
  refund_id           text,
  updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS payment_orders_open_idx ON payment_orders (phase)
  WHERE phase IN ('new', 'authorizing', 'authorized', 'capturing', 'voiding', 'refunding');
${OUTBOX_SCHEMA_SQL}
`;

export function createPool(databaseUrl: string, onError: (err: Error) => void): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 16 });
  pool.on('error', onError);
  return pool;
}

const RETRYABLE = new Set(['40001', '40P01']);

export async function tx<T>(pool: pg.Pool, fn: (c: pg.PoolClient) => Promise<T>): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    const client = await pool.connect();
    let broken = false;
    try {
      await client.query('BEGIN');
      const out = await fn(client);
      await client.query('COMMIT');
      return out;
    } catch (err) {
      await client.query('ROLLBACK').catch(() => {
        broken = true;
      });
      if (attempt < 6 && RETRYABLE.has((err as { code?: string }).code ?? '')) continue;
      throw err;
    } finally {
      client.release(broken);
    }
  }
}

export async function ensureSchema(pool: pg.Pool): Promise<void> {
  await tx(pool, async (c) => {
    await c.query('SELECT pg_advisory_xact_lock(hashtextextended($1, 0))', [SCHEMA_LOCK]);
    await c.query(SCHEMA_SQL);
  });
}
