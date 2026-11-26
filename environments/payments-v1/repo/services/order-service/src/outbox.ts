// Background publisher that drains the outbox to event-delivery (REQ-EVT-9). Rows are marked
// published only after event-delivery answers 202, so a kill at any point leads to a re-publish
// after restart; event-delivery deduplicates by event_id (REQ-DEL-2).

import type { OrderStore, OutboxRow } from './store.js';

export interface PublisherLogger {
  info(obj: object, msg?: string): void;
  warn(obj: object, msg?: string): void;
  error(obj: object, msg?: string): void;
}

export interface PublisherOptions {
  eventDeliveryUrl: string;
  logger: PublisherLogger;
  /** Idle poll interval when there is nothing to publish. */
  pollIntervalMs?: number;
  /** Per-request timeout for POST /publish. */
  requestTimeoutMs?: number;
  batchSize?: number;
  concurrency?: number;
}

const BACKOFF_BASE_MS = 100;
const BACKOFF_MAX_MS = 2000;

/** Retry delay after the given number of failed attempts (1-based), capped at 2 s. */
export function backoffMs(failedAttempts: number): number {
  const exp = Math.min(failedAttempts - 1, 10);
  return Math.min(BACKOFF_BASE_MS * 2 ** Math.max(exp, 0), BACKOFF_MAX_MS);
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
    private readonly store: OrderStore,
    private readonly options: PublisherOptions,
  ) {
    this.pollIntervalMs = options.pollIntervalMs ?? 200;
    this.requestTimeoutMs = options.requestTimeoutMs ?? 5000;
    this.batchSize = options.batchSize ?? 100;
    this.concurrency = options.concurrency ?? 16;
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
      function done() {
        clearTimeout(timer);
        resolve();
      }
      this.wake = () => {
        this.wake = null;
        done();
      };
    });
  }

  private async cycle(): Promise<number> {
    const rows = await this.store.duePublishable(this.batchSize);
    let next = 0;
    const worker = async () => {
      while (next < rows.length && !this.stopped) {
        const row = rows[next++];
        await this.publishOne(row);
      }
    };
    await Promise.all(Array.from({ length: Math.min(this.concurrency, rows.length) }, worker));
    return rows.length;
  }

  private async publishOne(row: OutboxRow): Promise<void> {
    let failure: string;
    try {
      const res = await fetch(`${this.options.eventDeliveryUrl}/publish`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(row.envelope),
        signal: AbortSignal.any([this.abort.signal, AbortSignal.timeout(this.requestTimeoutMs)]),
      });
      // Drain the body so the connection can be reused.
      await res.arrayBuffer().catch(() => undefined);
      if (res.status === 202) {
        await this.store.markPublished(row.seq);
        return;
      }
      failure = `HTTP ${res.status}`;
    } catch (err) {
      if (this.stopped) return;
      failure = err instanceof Error ? err.message : String(err);
    }
    const delay = backoffMs(row.attempts + 1);
    this.options.logger.warn(
      { event_id: row.envelope.event_id, type: row.envelope.type, attempts: row.attempts + 1, failure },
      'publish failed; will retry',
    );
    await this.store.markFailed(row.seq, delay, failure);
  }
}
