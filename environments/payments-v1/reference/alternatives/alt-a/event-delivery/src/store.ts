// Database access for event-delivery (alt-a).

import type pg from 'pg';
import { subscribersOf, type Envelope } from './envelope.js';

export interface Delivery {
  subscriber: string;
  key: string;
  position: number;
  envelope: Envelope;
}

/** Per submitted envelope: its new deliveries, or null when the event_id was already accepted. */
export type BatchOutcome = (Delivery[] | null)[];

export class DeliveryStore {
  constructor(private readonly pool: pg.Pool) {}

  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  /**
   * Stores a batch in one transaction, one row at a time in submission order, so that sequence
   * positions follow arrival order. Duplicate event_ids create nothing (REQ-DEL-2).
   */
  async storeBatch(envelopes: Envelope[]): Promise<BatchOutcome> {
    const client = await this.pool.connect();
    let broken = false;
    try {
      await client.query('BEGIN');
      const out: BatchOutcome = [];
      for (const env of envelopes) {
        const ins = await client.query(
          `INSERT INTO accepted_events (event_id, type, key, body) VALUES ($1, $2, $3, $4)
           ON CONFLICT (event_id) DO NOTHING RETURNING position::text AS position`,
          [env.event_id, env.type, env.key, JSON.stringify(env)],
        );
        if (ins.rows.length === 0) {
          out.push(null);
          continue;
        }
        const position = Number(ins.rows[0].position);
        const subs = subscribersOf(env.type);
        if (subs.length > 0) {
          await client.query(
            `INSERT INTO pending_deliveries (subscriber, position, key)
             SELECT s, $2::bigint, $3 FROM unnest($1::text[]) AS s`,
            [subs, position, env.key],
          );
        }
        out.push(subs.map((subscriber) => ({ subscriber, key: env.key, position, envelope: env })));
      }
      await client.query('COMMIT');
      return out;
    } catch (err) {
      await client.query('ROLLBACK').catch(() => {
        broken = true;
      });
      throw err;
    } finally {
      client.release(broken);
    }
  }

  /**
   * After a batch whose commit outcome is unknown: which of these event_ids are stored, and the
   * pending deliveries of those accepted after `afterPosition` (i.e. by that batch).
   */
  async resolveBatch(
    eventIds: string[],
    afterPosition: number,
  ): Promise<{ stored: Set<string>; deliveries: Delivery[] }> {
    const ids = await this.pool.query(
      'SELECT event_id FROM accepted_events WHERE event_id = ANY($1::text[])',
      [eventIds],
    );
    const rows = await this.pool.query(
      `SELECT d.subscriber, d.key, d.position::text AS position, e.body
         FROM pending_deliveries d JOIN accepted_events e ON e.position = d.position
        WHERE e.event_id = ANY($1::text[]) AND e.position > $2
        ORDER BY d.position, d.subscriber`,
      [eventIds, afterPosition],
    );
    return {
      stored: new Set(ids.rows.map((r) => r.event_id as string)),
      deliveries: rows.rows.map(toDelivery),
    };
  }

  /** Every unacknowledged delivery in acceptance order (startup rebuild). */
  async loadPending(): Promise<Delivery[]> {
    const res = await this.pool.query(
      `SELECT d.subscriber, d.key, d.position::text AS position, e.body
         FROM pending_deliveries d JOIN accepted_events e ON e.position = d.position
        ORDER BY d.position, d.subscriber`,
    );
    return res.rows.map(toDelivery);
  }

  async highestPosition(): Promise<number> {
    const res = await this.pool.query('SELECT coalesce(max(position), 0)::text AS p FROM accepted_events');
    return Number(res.rows[0].p);
  }

  async ack(subscriber: string, position: number): Promise<void> {
    await this.pool.query('DELETE FROM pending_deliveries WHERE subscriber = $1 AND position = $2', [
      subscriber,
      position,
    ]);
  }

  async pendingCount(): Promise<number> {
    const res = await this.pool.query('SELECT count(*)::int AS n FROM pending_deliveries');
    return res.rows[0].n as number;
  }
}

function toDelivery(r: Record<string, unknown>): Delivery {
  return {
    subscriber: r.subscriber as string,
    key: r.key as string,
    position: Number(r.position),
    envelope: r.body as Envelope,
  };
}
