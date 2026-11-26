// PostgreSQL pool, schema, and transaction helper.

import pg from 'pg';

// Any fixed 64-bit value; serializes concurrent schema creation by several instances.
const SCHEMA_LOCK_ID = 7_310_042_001;

export const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS orders (
  order_id         text PRIMARY KEY,
  customer_id      text NOT NULL,
  sku              text NOT NULL,
  quantity         integer NOT NULL,
  amount_minor     bigint NOT NULL,
  currency         text NOT NULL,
  state            text NOT NULL,
  cancel_reason    text,
  reservation_id   text,
  payment_id       text,
  idempotency_key  text UNIQUE,
  created_at       timestamptz NOT NULL,
  updated_at       timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_events (
  event_id      text PRIMARY KEY,
  type          text NOT NULL,
  order_id      text,
  processed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS outbox (
  seq              bigserial PRIMARY KEY,
  event_id         text NOT NULL UNIQUE,
  order_id         text NOT NULL,
  type             text NOT NULL,
  envelope         jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  attempts         integer NOT NULL DEFAULT 0,
  next_attempt_at  timestamptz NOT NULL DEFAULT now(),
  last_error       text,
  published_at     timestamptz
);

CREATE INDEX IF NOT EXISTS outbox_unpublished_idx
  ON outbox (order_id, seq) WHERE published_at IS NULL;
`;

export function createPool(databaseUrl: string, onError: (err: Error) => void): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 20 });
  // Idle clients can error (for example when the database restarts); never crash on that.
  pool.on('error', onError);
  return pool;
}

export async function ensureSchema(pool: pg.Pool): Promise<void> {
  await withTransaction(pool, async (client) => {
    await client.query('SELECT pg_advisory_xact_lock($1)', [SCHEMA_LOCK_ID]);
    await client.query(SCHEMA_SQL);
  });
}

export async function withTransaction<T>(
  pool: pg.Pool,
  fn: (client: pg.PoolClient) => Promise<T>,
): Promise<T> {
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
    throw err;
  } finally {
    // A client whose rollback failed is discarded instead of returned to the pool.
    client.release(broken);
  }
}
