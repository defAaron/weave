// PostgreSQL pool, schema, and transaction helpers for inventory-service.

import pg from 'pg';
import { OUTBOX_SCHEMA_SQL } from './outbox.js';

const SCHEMA_LOCK_ID = 7_310_042_083;

/**
 * stock:        one row per SKU. The CHECK constraints are a last line of defence for REQ-INV-2;
 *               every update is a single conditional statement, so they never fire in practice.
 * reservations: at most one row per order (primary key order_id, REQ-INV-3). `state` is one of
 *               active | committed | released | expired (a reservation, §5.2), or
 *               rejected (OrderPlaced answered with StockRejected) | cancelled (tombstone: the
 *               order was cancelled before its OrderPlaced arrived, REQ-INV-6).
 * inbox:        first receipt of every consumed event_id (diagnostics; idempotency itself is
 *               state-based, see store.ts).
 */
export const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS stock (
  sku         text PRIMARY KEY,
  available   integer NOT NULL CHECK (available >= 0),
  reserved    integer NOT NULL CHECK (reserved >= 0),
  sold        integer NOT NULL CHECK (sold >= 0),
  initial     integer NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reservations (
  order_id        text PRIMARY KEY,
  reservation_id  text UNIQUE,
  sku             text,
  quantity        integer,
  state           text NOT NULL,
  reason          text,
  expires_at      timestamptz,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS reservations_active_expiry_idx
  ON reservations (expires_at) WHERE state = 'active';
CREATE INDEX IF NOT EXISTS reservations_active_sku_idx
  ON reservations (sku) WHERE state = 'active';

CREATE TABLE IF NOT EXISTS inbox (
  event_id     text PRIMARY KEY,
  type         text NOT NULL,
  order_id     text,
  received_at  timestamptz NOT NULL DEFAULT now()
);
${OUTBOX_SCHEMA_SQL}
`;

export function createPool(databaseUrl: string, onError: (err: Error) => void): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 20 });
  pool.on('error', onError);
  return pool;
}

const RETRYABLE = new Set(['40001', '40P01']); // serialization failure, deadlock detected

/** Runs fn in a transaction; retries a few times on serialization failures and deadlocks. */
export async function withTransaction<T>(
  pool: pg.Pool,
  fn: (client: pg.PoolClient) => Promise<T>,
): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    const client = await pool.connect();
    let broken = false;
    try {
      await client.query('BEGIN');
      const result = await fn(client);
      await client.query('COMMIT');
      return result;
    } catch (err) {
      await client.query('ROLLBACK').catch(() => {
        broken = true;
      });
      const code = (err as { code?: string }).code;
      if (attempt < 5 && code !== undefined && RETRYABLE.has(code)) continue;
      throw err;
    } finally {
      client.release(broken);
    }
  }
}

export async function ensureSchema(pool: pg.Pool): Promise<void> {
  await withTransaction(pool, async (client) => {
    await client.query('SELECT pg_advisory_xact_lock($1)', [SCHEMA_LOCK_ID]);
    await client.query(SCHEMA_SQL);
  });
}
