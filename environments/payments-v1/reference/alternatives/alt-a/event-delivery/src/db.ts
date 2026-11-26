// PostgreSQL pool and schema for event-delivery (alt-a).

import pg from 'pg';

const SCHEMA_LOCK = 'alt-a:event-delivery:schema';

/**
 * accepted_events:    one row per accepted event_id. `position` comes from a sequence and is drawn
 *                     only by the single group-commit writer, one row at a time in arrival order,
 *                     with batches committed strictly one after another: position order is
 *                     acceptance order (REQ-DEL-4).
 * pending_deliveries: one row per (routed subscriber, event) not yet acknowledged; the row is
 *                     deleted when the subscriber acknowledges (REQ-DEL-1, REQ-DEL-7).
 */
export const SCHEMA_SQL = `
CREATE SEQUENCE IF NOT EXISTS accepted_position_seq;

CREATE TABLE IF NOT EXISTS accepted_events (
  position     bigint PRIMARY KEY DEFAULT nextval('accepted_position_seq'),
  event_id     text NOT NULL UNIQUE,
  type         text NOT NULL,
  key          text NOT NULL,
  body         jsonb NOT NULL,
  accepted_at  timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS pending_deliveries (
  subscriber   text NOT NULL,
  position     bigint NOT NULL REFERENCES accepted_events (position),
  key          text NOT NULL,
  PRIMARY KEY (subscriber, position)
);
`;

export function createPool(databaseUrl: string, onError: (err: Error) => void): pg.Pool {
  const pool = new pg.Pool({ connectionString: databaseUrl, max: 12 });
  pool.on('error', onError);
  return pool;
}

export async function ensureSchema(pool: pg.Pool): Promise<void> {
  const client = await pool.connect();
  let broken = false;
  try {
    await client.query('BEGIN');
    await client.query('SELECT pg_advisory_xact_lock(hashtextextended($1, 0))', [SCHEMA_LOCK]);
    await client.query(SCHEMA_SQL);
    await client.query('COMMIT');
  } catch (err) {
    await client.query('ROLLBACK').catch(() => {
      broken = true;
    });
    throw err;
  } finally {
    client.release(broken);
  }
}
