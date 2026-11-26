// PostgreSQL pool, schema, and transaction helpers for payment-service.

import pg from 'pg';
import { OUTBOX_SCHEMA_SQL } from './outbox.js';

const SCHEMA_LOCK_ID = 7_310_042_082;

/**
 * payments: one row per order. Created by the first PaymentRequested (requested = true) or by an
 *           OrderCancelled that arrived first (requested = false: a tombstone that keeps a later
 *           PaymentRequested from authorizing, REQ-PAY-7). See machine.ts for the columns.
 *           `version` increases on every change; the worker marks a row done only if it is
 *           unchanged since it was read, so a concurrent cancellation is never lost.
 * inbox:    first receipt of every consumed event_id (diagnostics; idempotency itself is
 *           state-based, see store.ts).
 */
export const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS payments (
  order_id            text PRIMARY KEY,
  requested           boolean NOT NULL DEFAULT false,
  amount_minor        bigint,
  currency            text,
  received_at         timestamptz,
  deadline_at         timestamptz,
  cancel_requested    boolean NOT NULL DEFAULT false,
  auth_state          text NOT NULL DEFAULT 'none',
  authorization_id    text,
  capture_state       text NOT NULL DEFAULT 'none',
  capture_started_at  timestamptz,
  capture_id          text,
  void_state          text NOT NULL DEFAULT 'none',
  refund_state        text NOT NULL DEFAULT 'none',
  refund_id           text,
  outcome             text,
  fail_reason         text,
  done                boolean NOT NULL DEFAULT false,
  version             integer NOT NULL DEFAULT 0,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS payments_open_idx ON payments (order_id) WHERE requested AND NOT done;
CREATE INDEX IF NOT EXISTS payments_deadline_idx ON payments (deadline_at)
  WHERE requested AND outcome IS NULL AND capture_state = 'none' AND NOT cancel_requested;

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
