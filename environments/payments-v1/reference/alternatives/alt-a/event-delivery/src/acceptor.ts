// Group-commit writer for POST /publish (alt-a).
//
// Every publish is queued in memory; one writer loop drains the queue in arrival order and stores a
// whole batch in a single transaction. Batches commit strictly one after another, so acceptance
// (commit) order equals position order for every key (REQ-DEL-4) without per-key locks. A publish is
// answered 202 only after its batch committed (REQ-DEL-1). New deliveries are handed to the
// scheduler in position order right after the commit.
//
// If a batch fails in a way that leaves its outcome unknown (for example the connection dropped
// during COMMIT), the writer finds out which events were stored before it accepts anything newer,
// so a later event of the same key can never overtake one whose commit was in doubt.

import type { Envelope } from './envelope.js';
import type { Delivery, DeliveryStore } from './store.js';

interface Waiter {
  envelope: Envelope;
  resolve: (accepted: boolean) => void;
  reject: (err: Error) => void;
}

export interface AcceptorLogger {
  warn(obj: object, msg?: string): void;
}

export class Acceptor {
  private queue: Waiter[] = [];
  private draining = false;
  private highWater = 0;
  private stopped = false;

  constructor(
    private readonly store: DeliveryStore,
    private readonly onDeliveries: (deliveries: Delivery[]) => void,
    private readonly logger: AcceptorLogger,
    private readonly maxBatch = 256,
  ) {}

  /** Highest position already handed to the scheduler (set from the database at startup). */
  setHighWater(position: number): void {
    this.highWater = Math.max(this.highWater, position);
  }

  /** Resolves true when newly accepted, false for a known event_id; rejects if not stored. */
  submit(envelope: Envelope): Promise<boolean> {
    return new Promise<boolean>((resolve, reject) => {
      if (this.stopped) return reject(new Error('shutting down'));
      this.queue.push({ envelope, resolve, reject });
      if (!this.draining) {
        this.draining = true;
        void this.drain();
      }
    });
  }

  stop(): void {
    this.stopped = true;
  }

  private async drain(): Promise<void> {
    try {
      while (this.queue.length > 0) {
        const batch = this.queue.splice(0, this.maxBatch);
        await this.commit(batch);
      }
    } finally {
      this.draining = false;
    }
  }

  private async commit(batch: Waiter[]): Promise<void> {
    let outcome;
    try {
      outcome = await this.store.storeBatch(batch.map((w) => w.envelope));
    } catch (err) {
      this.logger.warn({ err, size: batch.length }, 'publish batch failed; resolving its outcome');
      await this.resolveInDoubt(batch);
      return;
    }
    const fresh: Delivery[] = [];
    for (const ds of outcome) {
      if (ds === null) continue;
      for (const d of ds) {
        fresh.push(d);
        this.highWater = Math.max(this.highWater, d.position);
      }
    }
    if (fresh.length > 0) this.onDeliveries(fresh);
    batch.forEach((w, i) => w.resolve(outcome[i] !== null));
  }

  private async resolveInDoubt(batch: Waiter[]): Promise<void> {
    const ids = batch.map((w) => w.envelope.event_id);
    for (;;) {
      try {
        const { stored, deliveries } = await this.store.resolveBatch(ids, this.highWater);
        for (const d of deliveries) this.highWater = Math.max(this.highWater, d.position);
        if (deliveries.length > 0) this.onDeliveries(deliveries);
        const retry: Waiter[] = [];
        for (const w of batch) {
          if (stored.has(w.envelope.event_id)) w.resolve(true);
          else if (batch.length > 1) retry.push(w);
          else w.reject(new Error('publish not stored'));
        }
        // Isolate a poison envelope: store the rest one by one (still ahead of newer publishes).
        for (const w of retry) await this.commit([w]);
        return;
      } catch (err) {
        if (this.stopped) {
          for (const w of batch) w.reject(new Error('shutting down'));
          return;
        }
        this.logger.warn({ err }, 'cannot resolve publish batch yet; retrying');
        await new Promise((r) => setTimeout(r, 250));
      }
    }
  }
}
