// Delivery engine (§4.2). One sequential worker ("lane") per (subscriber, key) with unacknowledged
// deliveries:
//
// - A lane delivers the earliest-accepted unacked delivery of its (subscriber, key), retries it with
//   backoff until the subscriber acknowledges it (REQ-DEL-3), marks it acked in the database, and only
//   then reads the next one (REQ-DEL-4: head-of-line blocking only within the lane).
// - Lanes run concurrently, so a failing key or subscriber never blocks other lanes (REQ-DEL-5).
//   Outgoing requests share a FIFO limiter; a lane holds a slot only while its request is open,
//   never while it backs off, so a failing lane cannot starve the others.
// - The database is the only source of truth: lanes are (re)discovered from unacked rows at startup
//   and by a periodic safety-net scan, so a restart after SIGKILL resumes every pending delivery
//   (REQ-DEL-1, REQ-GEN-5). /publish wakes the affected lanes immediately (REQ-DEL-6).

import { backoffMs } from './backoff.js';
import type { DeliveryStore, PendingDelivery } from './store.js';

export interface DispatcherLogger {
  info(obj: object, msg?: string): void;
  warn(obj: object, msg?: string): void;
  error(obj: object, msg?: string): void;
}

export interface DispatcherOptions {
  transportUrl: string;
  logger: DispatcherLogger;
  /** Maximum concurrent requests to the transport. */
  maxInFlight?: number;
  /**
   * Per-request timeout. The transport itself answers within its forward delay plus 5 s, so this is
   * only a guard against a hung connection; a timeout counts as a failed attempt. It is generous on
   * purpose: an attempt abandoned early could still be forwarded after the next event of its lane.
   */
  requestTimeoutMs?: number;
  /** Interval of the safety-net scan for lanes with pending deliveries. */
  scanIntervalMs?: number;
  fetchImpl?: typeof fetch;
}

/** FIFO counting semaphore. */
export class Limiter {
  private active = 0;
  private readonly waiters: (() => void)[] = [];

  constructor(private readonly max: number) {}

  async acquire(): Promise<void> {
    if (this.active < this.max) {
      this.active++;
      return;
    }
    await new Promise<void>((resolve) => this.waiters.push(resolve));
  }

  release(): void {
    const next = this.waiters.shift();
    if (next) next();
    else this.active--;
  }

  get inUse(): number {
    return this.active;
  }

  get queued(): number {
    return this.waiters.length;
  }
}

interface Lane {
  subscriber: string;
  key: string;
  /** Set by notify(); tells a lane that found no work to look again before exiting. */
  dirty: boolean;
}

function laneId(subscriber: string, key: string): string {
  return `${subscriber}\u0000${key}`;
}

export class Dispatcher {
  private readonly lanes = new Map<string, Lane>();
  private readonly limiter: Limiter;
  private readonly requestTimeoutMs: number;
  private readonly scanIntervalMs: number;
  private readonly fetchImpl: typeof fetch;
  private abort = new AbortController();
  private stopped = true;
  private scanLoop: Promise<void> | null = null;
  private readonly laneTasks = new Set<Promise<void>>();

  constructor(
    private readonly store: DeliveryStore,
    private readonly options: DispatcherOptions,
  ) {
    this.limiter = new Limiter(options.maxInFlight ?? 256);
    this.requestTimeoutMs = options.requestTimeoutMs ?? 60_000;
    this.scanIntervalMs = options.scanIntervalMs ?? 1000;
    this.fetchImpl = options.fetchImpl ?? fetch;
  }

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.abort = new AbortController();
    this.scanLoop = this.runScan();
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.abort.abort();
    await this.scanLoop;
    await Promise.allSettled([...this.laneTasks]);
    this.scanLoop = null;
  }

  /** Number of lanes currently running (for diagnostics). */
  get activeLanes(): number {
    return this.lanes.size;
  }

  /** Called after a publish committed new deliveries for (subscriber, key). */
  notify(subscriber: string, key: string): void {
    if (this.stopped) return;
    const id = laneId(subscriber, key);
    const lane = this.lanes.get(id);
    if (lane) {
      lane.dirty = true;
      return;
    }
    this.startLane(id, subscriber, key);
  }

  private startLane(id: string, subscriber: string, key: string): void {
    const lane: Lane = { subscriber, key, dirty: false };
    this.lanes.set(id, lane);
    const task = this.runLane(lane)
      .catch((err) => this.options.logger.error({ err, subscriber, key }, 'lane crashed'))
      .finally(() => {
        // Synchronous with the lane's final "no work" check, so a later notify() starts a new lane.
        if (this.lanes.get(id) === lane) this.lanes.delete(id);
        this.laneTasks.delete(task);
      });
    this.laneTasks.add(task);
  }

  private async runScan(): Promise<void> {
    while (!this.stopped) {
      try {
        const pending = await this.store.pendingLanes();
        for (const { subscriber, key } of pending) {
          if (this.stopped) break;
          const id = laneId(subscriber, key);
          if (!this.lanes.has(id)) this.startLane(id, subscriber, key);
        }
      } catch (err) {
        if (!this.stopped) this.options.logger.warn({ err }, 'pending-lane scan failed');
      }
      await this.sleep(this.scanIntervalMs);
    }
  }

  private async runLane(lane: Lane): Promise<void> {
    while (!this.stopped) {
      lane.dirty = false;
      let head: PendingDelivery | null;
      try {
        head = await this.store.laneHead(lane.subscriber, lane.key);
      } catch (err) {
        if (this.stopped) return;
        this.options.logger.warn({ err, subscriber: lane.subscriber }, 'reading lane head failed');
        await this.sleep(500);
        continue;
      }
      if (head === null) {
        if (lane.dirty) continue;
        return;
      }
      await this.deliverUntilAcked(head);
    }
  }

  /** Delivers one event to one subscriber until it is acknowledged (or the dispatcher stops). */
  private async deliverUntilAcked(d: PendingDelivery): Promise<void> {
    let failures = 0;
    let attempts = 0;
    let lastFailure = '';
    while (!this.stopped) {
      attempts++;
      const outcome = await this.attempt(d);
      if (this.stopped) return;
      if (typeof outcome === 'number' && outcome >= 200 && outcome < 300) {
        await this.persistAck(d, attempts, String(outcome));
        return;
      }
      failures++;
      lastFailure = String(outcome);
      if (failures === 1 || failures % 20 === 0) {
        this.options.logger.info(
          { event_id: d.envelope.event_id, type: d.envelope.type, subscriber: d.subscriber, failures, lastFailure },
          'delivery not acknowledged; retrying',
        );
      }
      await this.sleep(backoffMs(failures));
    }
  }

  /** One POST through the transport. Returns the HTTP status or an error description. */
  private async attempt(d: PendingDelivery): Promise<number | string> {
    await this.limiter.acquire();
    try {
      if (this.stopped) return 'stopped';
      const res = await this.fetchImpl(`${this.options.transportUrl}/deliver/${d.subscriber}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(d.envelope),
        signal: AbortSignal.any([this.abort.signal, AbortSignal.timeout(this.requestTimeoutMs)]),
      });
      await res.arrayBuffer().catch(() => undefined);
      return res.status;
    } catch (err) {
      return err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    } finally {
      this.limiter.release();
    }
  }

  /** Records the acknowledgement; retried until the database accepts it. */
  private async persistAck(d: PendingDelivery, attempts: number, status: string): Promise<void> {
    for (;;) {
      try {
        await this.store.markAcked(d.subscriber, d.eventSeq, attempts, status);
        return;
      } catch (err) {
        if (this.stopped) return;
        this.options.logger.warn({ err, event_id: d.envelope.event_id }, 'recording ack failed; retrying');
        await this.sleep(500);
      }
    }
  }

  private sleep(ms: number): Promise<void> {
    if (this.stopped) return Promise.resolve();
    const signal = this.abort.signal;
    return new Promise((resolve) => {
      const timer = setTimeout(done, ms);
      function done() {
        clearTimeout(timer);
        signal.removeEventListener('abort', done);
        resolve();
      }
      signal.addEventListener('abort', done, { once: true });
    });
  }
}
