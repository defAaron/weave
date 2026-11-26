// PostgreSQL pool, schema, and transaction helper for event-delivery.

import pg from 'pg';

// Serializes concurrent schema creation (any fixed 64-bit value).
const SCHEMA_LOCK_ID = 7_310_042_084;

/**
 * events:     one row per accepted event_id (the publish dedup key). `seq` is the acceptance
 *             order: publishes of one key are serialized by an advisory lock, so for a given key
 *             seq order equals commit (acceptance) order.
 * deliveries: one row per (event, routed subscriber); acked_at is set once the subscriber
 *             acknowledged it. Unacked rows are the pending work (REQ-DEL-1, REQ-DEL-7).
 */
export const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS events (
  seq          bigserial PRIMARY KEY,
  event_id     text NOT NULL UNIQUE,
  type         text NOT NULL,
  key          text NOT NULL,
  envelope     jsonb NOT NULL,
  accepted_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS deliveries (
  subscriber   text NOT NULL,
  event_seq    bigint NOT NULL REFERENCES events (seq),
  key          text NOT NULL,
  attempts     integer NOT NULL DEFAULT 0,
  last_status  text,
  acked_at     timestamptz,
  PRIMARY KEY (subscriber, event_seq)
);

CREATE INDEX IF NOT EXISTS deliveries_pending_idx
  ON deliveries (subscriber, key, event_seq) WHERE acked_at IS NULL;
`;

export function createPool(databaseUrl: string, onError: (err: Error) => void): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 20 });
  pool.on('error', onError);
  return pool;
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
    client.release(broken);
  }
}

export async function ensureSchema(pool: pg.Pool): Promise<void> {
  await withTransaction(pool, async (client) => {
    await client.query('SELECT pg_advisory_xact_lock($1)', [SCHEMA_LOCK_ID]);
    await client.query(SCHEMA_SQL);
  });
}
