// Transactional outbox (REQ-EVT-9) and envelopes with deterministic ids (REQ-EVT-1 … REQ-EVT-3).
//
// Every outgoing event is inserted into `outbox` in the same transaction as the state change that
// causes it. A background publisher drains due rows with POST {EVENT_DELIVERY_URL}/publish and
// marks a row published only after a 202. A kill at any point therefore leads to a re-publish of
// the same envelope (same event_id) after restart, which event-delivery deduplicates (REQ-DEL-2).
// Events of one order are published in commit order: a row is not sent until every earlier row of
// the same order was accepted.

import type pg from 'pg';
import { v5 as uuidv5 } from 'uuid';

export const EVENT_NAMESPACE = '6f1c7d3e-2b8a-4e59-9a41-3c5d7e9f0b12';

export interface Envelope {
  event_id: string;
  type: string;
  key: string;
  producer: string;
  occurred_at: string;
  payload: Record<string, unknown>;
}

/** UUIDv5 of "<type>:<order_id>" in the contract namespace (REQ-EVT-2). */
export function eventId(type: string, orderId: string): string {
  return uuidv5(`${type}:${orderId}`, EVENT_NAMESPACE);
}

export function buildEnvelope(
  producer: string,
  type: string,
  orderId: string,
  payload: Record<string, unknown>,
  occurredAt: Date,
): Envelope {
  return {
    event_id: eventId(type, orderId),
    type,
    key: orderId,
    producer,
    occurred_at: occurredAt.toISOString(),
    payload: { ...payload, order_id: orderId },
  };
}

export const OUTBOX_SCHEMA_SQL = `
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

/**
 * Inserts an event into the outbox inside the caller's transaction. Each type occurs at most once
 * per order, so a second insert of the same logical event is a no-op. Returns true if inserted.
 */
export async function enqueue(
  client: pg.PoolClient,
  producer: string,
  type: string,
  orderId: string,
  payload: Record<string, unknown>,
  now: Date,
): Promise<boolean> {
  const envelope = buildEnvelope(producer, type, orderId, payload, now);
  const res = await client.query(
    `INSERT INTO outbox (event_id, order_id, type, envelope) VALUES ($1, $2, $3, $4)
     ON CONFLICT (event_id) DO NOTHING`,
    [envelope.event_id, orderId, type, JSON.stringify(envelope)],
  );
  return (res.rowCount ?? 0) > 0;
}

export async function pendingOutboxCount(pool: pg.Pool): Promise<number> {
  const res = await pool.query('SELECT count(*)::int AS n FROM outbox WHERE published_at IS NULL');
  return res.rows[0].n as number;
}

export interface PublisherLogger {
  warn(obj: object, msg?: string): void;
  error(obj: object, msg?: string): void;
}

export interface PublisherOptions {
  eventDeliveryUrl: string;
  logger: PublisherLogger;
  pollIntervalMs?: number;
  requestTimeoutMs?: number;
  batchSize?: number;
  concurrency?: number;
}

/** Publish retry delay after `failures` failed attempts: 50 ms doubling, capped at 1 s. */
export function publishBackoffMs(failures: number): number {
  const exp = Math.min(Math.max(failures - 1, 0), 10);
  return Math.min(50 * 2 ** exp, 1000);
}

interface OutboxRow {
  seq: string;
  attempts: number;
  envelope: Envelope;
}

export class OutboxPublisher {
  private readonly pollIntervalMs: number;
  private readonly requestTimeoutMs: number;
  private readonly batchSize: number;
  private readonly concurrency: number;
  private abort = new AbortController();
  private stopped = true;
  private dirty = false;
  private wake: (() => void) | null = null;
  private loop: Promise<void> | null = null;

  constructor(
    private readonly pool: pg.Pool,
    private readonly options: PublisherOptions,
  ) {
    this.pollIntervalMs = options.pollIntervalMs ?? 100;
    this.requestTimeoutMs = options.requestTimeoutMs ?? 5000;
    this.batchSize = options.batchSize ?? 200;
    this.concurrency = options.concurrency ?? 32;
  }

  start(): void {
    if (this.loop) return;
    this.stopped = false;
    this.abort = new AbortController();
    this.loop = this.run();
  }

  /** Signals that new outbox rows were committed. */
  notify(): void {
    this.dirty = true;
    this.wake?.();
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.abort.abort();
    this.wake?.();
    await this.loop;
    this.loop = null;
  }

  private async run(): Promise<void> {
    while (!this.stopped) {
      this.dirty = false;
      let found = 0;
      try {
        found = await this.cycle();
      } catch (err) {
        if (!this.stopped) this.options.logger.error({ err }, 'outbox cycle failed');
      }
      if (this.stopped) break;
      if (found === 0 && !this.dirty) await this.sleep(this.pollIntervalMs);
    }
  }

  private sleep(ms: number): Promise<void> {
    return new Promise((resolve) => {
      const timer = setTimeout(done, ms);
      const self = this;
      function done() {
        clearTimeout(timer);
        self.wake = null;
        resolve();
      }
      this.wake = done;
    });
  }

  /** Oldest unpublished due row of each order (per-order commit order). */
  private async due(): Promise<OutboxRow[]> {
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
      [this.batchSize],
    );
    return res.rows.map((r) => ({
      seq: r.seq as string,
      attempts: Number(r.attempts),
      envelope: r.envelope as Envelope,
    }));
  }

  private async cycle(): Promise<number> {
    const rows = await this.due();
    let next = 0;
    let published = 0;
    const worker = async () => {
      while (next < rows.length && !this.stopped) {
        const row = rows[next++];
        if (await this.publishOne(row)) published++;
      }
    };
    await Promise.all(Array.from({ length: Math.min(this.concurrency, rows.length) }, worker));
    // Only loop immediately when progress was made; failed rows wait for their backoff.
    return published;
  }

  private async publishOne(row: OutboxRow): Promise<boolean> {
    let failure: string;
    try {
      const res = await fetch(`${this.options.eventDeliveryUrl}/publish`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(row.envelope),
        signal: AbortSignal.any([this.abort.signal, AbortSignal.timeout(this.requestTimeoutMs)]),
      });
      await res.arrayBuffer().catch(() => undefined);
      if (res.status === 202) {
        await this.pool.query('UPDATE outbox SET published_at = now() WHERE seq = $1', [row.seq]);
        return true;
      }
      failure = `HTTP ${res.status}`;
    } catch (err) {
      if (this.stopped) return false;
      failure = err instanceof Error ? err.message : String(err);
    }
    if (row.attempts === 0 || (row.attempts + 1) % 20 === 0) {
      this.options.logger.warn(
        { event_id: row.envelope.event_id, type: row.envelope.type, attempts: row.attempts + 1, failure },
        'publish failed; will retry',
      );
    }
    await this.pool
      .query(
        `UPDATE outbox
            SET attempts = attempts + 1,
                next_attempt_at = now() + make_interval(secs => $2::double precision / 1000),
                last_error = $3
          WHERE seq = $1`,
        [row.seq, publishBackoffMs(row.attempts + 1), failure.slice(0, 500)],
      )
      .catch(() => undefined);
    return false;
  }
}
