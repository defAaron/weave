// All database access for event-delivery.

import type pg from 'pg';
import { withTransaction } from './db.js';
import { routeFor, type Envelope } from './envelope.js';

export interface PublishResult {
  /** True when this call accepted a new event_id (false for a duplicate publish). */
  accepted: boolean;
  /** Lanes (subscriber, key) that received a new delivery. */
  lanes: { subscriber: string; key: string }[];
}

export interface PendingDelivery {
  subscriber: string;
  eventSeq: string;
  key: string;
  envelope: Envelope;
}

export class DeliveryStore {
  constructor(private readonly pool: pg.Pool) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  /**
   * Durably accepts an envelope (REQ-DEL-1) and creates one delivery per routed subscriber, all in
   * one transaction. A repeated event_id creates nothing (REQ-DEL-2). Publishes of the same key are
   * serialized with a transaction-scoped advisory lock so that `seq` order equals acceptance order
   * per key (REQ-DEL-4).
   */
  async publish(envelope: Envelope): Promise<PublishResult> {
    return withTransaction(this.pool, async (client) => {
      await client.query('SELECT pg_advisory_xact_lock(hashtextextended($1, 84))', [envelope.key]);
      const inserted = await client.query(
        `INSERT INTO events (event_id, type, key, envelope) VALUES ($1, $2, $3, $4)
         ON CONFLICT (event_id) DO NOTHING
         RETURNING seq::text AS seq`,
        [envelope.event_id, envelope.type, envelope.key, JSON.stringify(envelope)],
      );
      if (inserted.rows.length === 0) return { accepted: false, lanes: [] };
      const seq = inserted.rows[0].seq as string;
      const subscribers = [...routeFor(envelope.type)];
      if (subscribers.length > 0) {
        await client.query(
          `INSERT INTO deliveries (subscriber, event_seq, key)
           SELECT s, $2::bigint, $3 FROM unnest($1::text[]) AS s`,
          [subscribers, seq, envelope.key],
        );
      }
      return { accepted: true, lanes: subscribers.map((subscriber) => ({ subscriber, key: envelope.key })) };
    });
  }

  /** The earliest-accepted unacknowledged delivery of one (subscriber, key) lane, if any. */
  async laneHead(subscriber: string, key: string): Promise<PendingDelivery | null> {
    const res = await this.pool.query(
      `SELECT d.event_seq::text AS seq, e.envelope
         FROM deliveries d JOIN events e ON e.seq = d.event_seq
        WHERE d.subscriber = $1 AND d.key = $2 AND d.acked_at IS NULL
        ORDER BY d.event_seq
        LIMIT 1`,
      [subscriber, key],
    );
    if (res.rows.length === 0) return null;
    return {
      subscriber,
      key,
      eventSeq: res.rows[0].seq as string,
      envelope: res.rows[0].envelope as Envelope,
    };
  }

  /** Every lane with unacknowledged deliveries (used at startup and by the safety-net scan). */
  async pendingLanes(): Promise<{ subscriber: string; key: string }[]> {
    const res = await this.pool.query(
      'SELECT DISTINCT subscriber, key FROM deliveries WHERE acked_at IS NULL',
    );
    return res.rows.map((r) => ({ subscriber: r.subscriber as string, key: r.key as string }));
  }

  async markAcked(subscriber: string, eventSeq: string, attempts: number, status: string): Promise<void> {
    await this.pool.query(
      `UPDATE deliveries SET acked_at = now(), attempts = attempts + $3, last_status = $4
        WHERE subscriber = $1 AND event_seq = $2 AND acked_at IS NULL`,
      [subscriber, eventSeq, attempts, status],
    );
  }

  async pendingCount(): Promise<number> {
    const res = await this.pool.query(
      'SELECT count(*)::int AS n FROM deliveries WHERE acked_at IS NULL',
    );
    return res.rows[0].n as number;
  }
}
