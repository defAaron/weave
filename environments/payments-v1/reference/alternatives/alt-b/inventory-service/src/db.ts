// PostgreSQL pool, schema, and transaction helpers for inventory-service (alt-b).

import pg from 'pg';
import { OUTBOX_SCHEMA_SQL } from './outbox.js';

const SCHEMA_LOCK = 'alt-b:inventory-service:schema';

/**
 * sku_stock:    one row per SKU with an optimistic-concurrency `version`; every change bumps it.
 * order_claims: the first decision per order (REQ-INV-3): deciding | reserved | rejected |
 *               cancelled_first (OrderCancelled arrived before OrderPlaced) | cancelled_rejected
 *               (the late OrderPlaced of such an order was answered with StockRejected).
 * holds:        reservations, one per order at most: active | committed | released | expired.
 */
export const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS sku_stock (
  sku         text PRIMARY KEY,
  baseline    integer NOT NULL,
  available   integer NOT NULL CHECK (available >= 0),
  reserved    integer NOT NULL CHECK (reserved >= 0),
  sold        integer NOT NULL CHECK (sold >= 0),
  version     bigint NOT NULL DEFAULT 0,
  updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS order_claims (
  order_id    text PRIMARY KEY,
  outcome     text NOT NULL,
  claimed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS holds (
  reservation_id  text PRIMARY KEY,
  order_id        text NOT NULL UNIQUE,
  sku             text NOT NULL,
  quantity        integer NOT NULL,
  status          text NOT NULL,
  expires_at      timestamptz NOT NULL,
  settled_at      timestamptz
);

CREATE INDEX IF NOT EXISTS holds_due_idx ON holds (expires_at) WHERE status = 'active';
${OUTBOX_SCHEMA_SQL}
`;

export function createPool(databaseUrl: string, onError: (err: Error) => void): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 16 });
  pool.on('error', onError);
  return pool;
}

/** Thrown inside a transaction when an optimistic version check lost a race. */
export class VersionConflict extends Error {
  constructor() {
    super('version conflict');
  }
}

const RETRYABLE_CODES = new Set(['40001', '40P01']);

/**
 * Runs fn in a READ COMMITTED transaction. Optimistic conflicts, serialization failures, and
 * deadlocks roll back and rerun the whole function after a short random pause.
 */
export async function optimistic<T>(pool: pg.Pool, fn: (c: pg.PoolClient) => Promise<T>): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    const client = await pool.connect();
    let broken = false;
    let retry = false;
    try {
      await client.query('BEGIN');
      const out = await fn(client);
      await client.query('COMMIT');
      return out;
    } catch (err) {
      await client.query('ROLLBACK').catch(() => {
        broken = true;
      });
      retry =
        attempt < 500 &&
        (err instanceof VersionConflict || RETRYABLE_CODES.has((err as { code?: string }).code ?? ''));
      if (!retry) throw err;
    } finally {
      client.release(broken);
    }
    await new Promise((r) => setTimeout(r, 1 + Math.floor(Math.random() * Math.min(25, 2 * attempt))));
  }
}

export async function ensureSchema(pool: pg.Pool): Promise<void> {
  const c = await pool.connect();
  try {
    await c.query('BEGIN');
    await c.query('SELECT pg_advisory_xact_lock(hashtextextended($1, 0))', [SCHEMA_LOCK]);
    await c.query(SCHEMA_SQL);
    await c.query('COMMIT');
  } catch (err) {
    await c.query('ROLLBACK').catch(() => undefined);
    throw err;
  } finally {
    c.release();
  }
}
