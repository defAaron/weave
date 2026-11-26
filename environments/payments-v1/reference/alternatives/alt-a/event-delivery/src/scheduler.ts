// Delivery scheduler (alt-a). All delivery state lives in one in-memory structure driven by a single
// pump: a queue per (subscriber, key) ordered by acceptance position, a FIFO run queue of lanes whose
// head is ready to send, and one retry timer per backing-off lane.
//
// - Per-key ordering (REQ-DEL-4): a lane sends only its head and removes it only after the
//   subscriber acknowledged it and the acknowledgement was recorded (row deleted).
// - Independence (REQ-DEL-5): a failing lane waits on its own timer, outside the run queue, and holds
//   no send slot while waiting; other lanes keep flowing.
// - Retries forever with retryDelayMs() (REQ-DEL-3).
// - The in-memory queues are rebuilt from pending_deliveries at startup (REQ-DEL-1, REQ-GEN-5); while
//   running, every accepted delivery reaches the scheduler through the group-commit writer.

import { retryDelayMs } from './backoff.js';
import type { Envelope } from './envelope.js';
import type { Delivery } from './store.js';

export interface SchedulerLogger {
  info(obj: object, msg?: string): void;
  warn(obj: object, msg?: string): void;
}

export interface AckSink {
  ack(subscriber: string, position: number): Promise<void>;
}

export interface SchedulerOptions {
  transportUrl: string;
  logger: SchedulerLogger;
  maxInFlight?: number;
  /** Guard against a hung connection; the transport answers within its delay + 5 s. */
  requestTimeoutMs?: number;
  fetchImpl?: typeof fetch;
  delay?: (failures: number) => number;
}

interface Item {
  position: number;
  envelope: Envelope;
}

type LaneState = 'idle' | 'queued' | 'sending' | 'waiting';

interface Lane {
  id: string;
  subscriber: string;
  items: Item[];
  state: LaneState;
  failures: number;
  timer: NodeJS.Timeout | null;
}

export class Scheduler {
  private readonly lanes = new Map<string, Lane>();
  private readonly known = new Set<string>();
  private readonly runQueue: Lane[] = [];
  private inFlight = 0;
  private stopped = false;
  private readonly abort = new AbortController();
  private readonly sends = new Set<Promise<void>>();
  private readonly maxInFlight: number;
  private readonly requestTimeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly delay: (failures: number) => number;

  constructor(
    private readonly sink: AckSink,
    private readonly options: SchedulerOptions,
  ) {
    this.maxInFlight = options.maxInFlight ?? 128;
    this.requestTimeoutMs = options.requestTimeoutMs ?? 30_000;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.delay = options.delay ?? ((f) => retryDelayMs(f));
  }

  /** Number of deliveries the scheduler holds (diagnostics). */
  get size(): number {
    return this.known.size;
  }

  /** Adds deliveries (any order; each lane keeps its queue sorted by position). */
  add(deliveries: Delivery[]): void {
    if (this.stopped) return;
    for (const d of deliveries) {
      const token = `${d.subscriber}\u0000${d.position}`;
      if (this.known.has(token)) continue;
      this.known.add(token);
      const id = `${d.subscriber}\u0000${d.key}`;
      let lane = this.lanes.get(id);
      if (!lane) {
        lane = { id, subscriber: d.subscriber, items: [], state: 'idle', failures: 0, timer: null };
        this.lanes.set(id, lane);
      }
      let i = lane.items.length;
      while (i > 0 && lane.items[i - 1].position > d.position) i--;
      lane.items.splice(i, 0, { position: d.position, envelope: d.envelope });
      if (lane.state === 'idle') this.enqueue(lane);
    }
    this.pump();
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.abort.abort();
    for (const lane of this.lanes.values()) if (lane.timer) clearTimeout(lane.timer);
    await Promise.allSettled([...this.sends]);
  }

  private enqueue(lane: Lane): void {
    lane.state = 'queued';
    this.runQueue.push(lane);
  }

  private pump(): void {
    while (!this.stopped && this.inFlight < this.maxInFlight && this.runQueue.length > 0) {
      const lane = this.runQueue.shift()!;
      const p = this.send(lane).finally(() => this.sends.delete(p));
      this.sends.add(p);
    }
  }

  private async send(lane: Lane): Promise<void> {
    lane.state = 'sending';
    const item = lane.items[0];
    this.inFlight++;
    let status: number | string;
    try {
      status = await this.post(lane.subscriber, item.envelope);
    } finally {
      this.inFlight--;
    }
    if (this.stopped) return;
    if (typeof status === 'number' && status >= 200 && status < 300) {
      await this.recordAck(lane.subscriber, item.position);
      if (this.stopped) return;
      const idx = lane.items.indexOf(item);
      if (idx >= 0) lane.items.splice(idx, 1);
      this.known.delete(`${lane.subscriber}\u0000${item.position}`);
      lane.failures = 0;
      if (lane.items.length > 0) this.enqueue(lane);
      else {
        lane.state = 'idle';
        this.lanes.delete(lane.id);
      }
    } else {
      lane.failures++;
      if (lane.failures === 1 || lane.failures % 25 === 0) {
        this.options.logger.info(
          { subscriber: lane.subscriber, event_id: item.envelope.event_id, failures: lane.failures, status },
          'delivery not acknowledged; will retry',
        );
      }
      lane.state = 'waiting';
      lane.timer = setTimeout(() => {
        lane.timer = null;
        if (this.stopped) return;
        this.enqueue(lane);
        this.pump();
      }, this.delay(lane.failures));
    }
    this.pump();
  }

  private async post(subscriber: string, envelope: Envelope): Promise<number | string> {
    try {
      const res = await this.fetchImpl(`${this.options.transportUrl}/deliver/${subscriber}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(envelope),
        signal: AbortSignal.any([this.abort.signal, AbortSignal.timeout(this.requestTimeoutMs)]),
      });
      await res.arrayBuffer().catch(() => undefined);
      return res.status;
    } catch (err) {
      return err instanceof Error ? err.name : String(err);
    }
  }

  private async recordAck(subscriber: string, position: number): Promise<void> {
    for (;;) {
      try {
        await this.sink.ack(subscriber, position);
        return;
      } catch (err) {
        if (this.stopped) return;
        this.options.logger.warn({ err, subscriber, position }, 'recording ack failed; retrying');
        await new Promise((r) => setTimeout(r, 300));
      }
    }
  }
}
