// Drives payments through the gateway. One driver per order runs at a time in this process; it
// re-reads the row before every step and performs at most one gateway call per step, so killing
// the process at any instant only repeats a call with the same Idempotency-Key (REQ-PAY-1/2/3).
// In-memory state (which drivers run) is an optimization: open rows are rediscovered from the
// database at startup and by a periodic scan, and deadlines are enforced by a separate sweeper so
// that a hung gateway call cannot delay PaymentFailed (deadline_exceeded).

import type { GatewayClient, GatewayResult } from './gateway.js';
import { gatewayRetryDelayMs, idempotencyKey, nextAction, type PaymentRow } from './machine.js';
import type { PaymentStore } from './store.js';

export interface WorkerLogger {
  info(obj: object, msg?: string): void;
  warn(obj: object, msg?: string): void;
  error(obj: object, msg?: string): void;
}

export interface WorkerOptions {
  logger: WorkerLogger;
  /** Called after a transaction that may have written outbox rows has committed. */
  onOutboxWrite: () => void;
  scanIntervalMs?: number;
  deadlineSweepMs?: number;
}

export class PaymentWorker {
  private readonly running = new Set<string>();
  private readonly tasks = new Set<Promise<void>>();
  private stopped = true;
  private loops: Promise<void>[] = [];
  private abort = new AbortController();

  constructor(
    private readonly store: PaymentStore,
    private readonly gateway: GatewayClient,
    private readonly options: WorkerOptions,
  ) {}

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.abort = new AbortController();
    this.loops = [this.scanLoop(), this.deadlineLoop()];
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.abort.abort();
    await Promise.allSettled(this.loops);
    await Promise.allSettled([...this.tasks]);
  }

  /** Ensures a driver runs for the order. */
  kick(orderId: string): void {
    if (this.stopped || this.running.has(orderId)) return;
    this.running.add(orderId);
    const task = this.drive(orderId)
      .catch((err) => this.options.logger.error({ err, order_id: orderId }, 'payment driver crashed'))
      .finally(() => {
        this.running.delete(orderId);
        this.tasks.delete(task);
      });
    this.tasks.add(task);
  }

  private async scanLoop(): Promise<void> {
    while (!this.stopped) {
      try {
        for (const id of await this.store.openPayments()) this.kick(id);
      } catch (err) {
        if (!this.stopped) this.options.logger.warn({ err }, 'open-payment scan failed');
      }
      await this.sleep(this.options.scanIntervalMs ?? 1000);
    }
  }

  private async deadlineLoop(): Promise<void> {
    while (!this.stopped) {
      try {
        const failed = await this.store.failDeadline(new Date());
        if (failed.length > 0) {
          this.options.onOutboxWrite();
          for (const id of failed) this.kick(id);
        }
      } catch (err) {
        if (!this.stopped) this.options.logger.warn({ err }, 'deadline sweep failed');
      }
      await this.sleep(this.options.deadlineSweepMs ?? 100);
    }
  }

  private async drive(orderId: string): Promise<void> {
    let failures = 0;
    while (!this.stopped) {
      let row: PaymentRow | null;
      try {
        row = await this.store.get(orderId);
      } catch (err) {
        this.options.logger.warn({ err, order_id: orderId }, 'loading payment failed');
        await this.sleep(500);
        continue;
      }
      if (row === null) return;
      const now = new Date();
      const action = nextAction(row, now);
      try {
        if (action === 'done') {
          if (await this.store.markDone(orderId, row.version)) return;
          continue; // changed concurrently (for example cancelled): look again
        }
        const result = await this.step(row, action, now);
        if (result === 'retry') {
          failures++;
          await this.sleep(gatewayRetryDelayMs(failures, false));
        } else if (result === 'retry_after_timeout') {
          failures++;
          await this.sleep(gatewayRetryDelayMs(failures, true));
        } else {
          failures = 0;
        }
      } catch (err) {
        this.options.logger.warn({ err, order_id: orderId, action }, 'payment step failed; retrying');
        await this.sleep(500);
      }
    }
  }

  /** Performs one step. Returns whether the step should be retried after a delay. */
  private async step(
    row: PaymentRow,
    action: Exclude<ReturnType<typeof nextAction>, 'done'>,
    now: Date,
  ): Promise<'progress' | 'retry' | 'retry_after_timeout'> {
    const id = row.order_id;
    switch (action) {
      case 'fail_deadline': {
        const failed = await this.store.failDeadline(now, id);
        if (failed.length > 0) this.options.onOutboxWrite();
        return 'progress';
      }

      case 'authorize': {
        if (row.auth_state === 'none') {
          // Persist "may have been sent" before sending, so a restart resolves and voids it.
          await this.store.markAuthAttempted(id, now);
          return 'progress';
        }
        const r = await this.gateway.authorize(id, idempotencyKey(id, 'authorize'), row.amount_minor!, row.currency!);
        if (r.kind === 'ok' && typeof r.body.authorization_id === 'string') {
          await this.store.recordAuthorized(id, r.body.authorization_id, new Date());
          return 'progress';
        }
        if (r.kind === 'declined' || r.kind === 'conflict' || r.kind === 'rejected') {
          if (r.kind !== 'declined') this.logDefinitive(id, 'authorize', r);
          if (await this.store.recordAuthFailed(id, r.kind === 'declined' ? 'declined' : 'error', new Date())) {
            this.options.onOutboxWrite();
          }
          return 'progress';
        }
        return this.retryKind(id, 'authorize', r);
      }

      case 'start_capture':
        await this.store.startCapture(id, now);
        return 'progress'; // either started (next step: capture) or re-evaluated next iteration

      case 'capture': {
        const r = await this.gateway.capture(row.authorization_id!, idempotencyKey(id, 'capture'));
        if (r.kind === 'ok' && typeof r.body.capture_id === 'string') {
          if (await this.store.recordCaptured(id, r.body.capture_id, new Date())) this.options.onOutboxWrite();
          return 'progress';
        }
        if (r.kind === 'conflict' || r.kind === 'rejected' || r.kind === 'declined') {
          this.logDefinitive(id, 'capture', r);
          if (await this.store.recordCaptureFailed(id, new Date())) this.options.onOutboxWrite();
          return 'progress';
        }
        return this.retryKind(id, 'capture', r);
      }

      case 'void': {
        const r = await this.gateway.void(row.authorization_id!, idempotencyKey(id, 'void'));
        if (r.kind === 'ok') {
          await this.store.recordVoid(id, 'done', new Date());
          return 'progress';
        }
        if (r.kind === 'conflict' || r.kind === 'rejected' || r.kind === 'declined') {
          this.logDefinitive(id, 'void', r);
          await this.store.recordVoid(id, 'error', new Date());
          return 'progress';
        }
        return this.retryKind(id, 'void', r);
      }

      case 'refund': {
        const r = await this.gateway.refund(row.capture_id!, idempotencyKey(id, 'refund'));
        if (r.kind === 'ok') {
          const refundId = typeof r.body.refund_id === 'string' ? r.body.refund_id : null;
          await this.store.recordRefund(id, 'done', refundId, new Date());
          return 'progress';
        }
        if (r.kind === 'conflict' || r.kind === 'rejected' || r.kind === 'declined') {
          this.logDefinitive(id, 'refund', r);
          await this.store.recordRefund(id, 'error', null, new Date());
          return 'progress';
        }
        return this.retryKind(id, 'refund', r);
      }
    }
  }

  private retryKind(orderId: string, op: string, r: GatewayResult): 'retry' | 'retry_after_timeout' {
    if (r.kind === 'uncertain') {
      this.options.logger.info({ order_id: orderId, op, detail: r.detail }, 'gateway call uncertain; retrying with the same key');
      return r.timedOut ? 'retry_after_timeout' : 'retry';
    }
    // A 2xx without the expected id: treat as uncertain and ask again with the same key.
    this.options.logger.warn({ order_id: orderId, op, result: r }, 'unexpected gateway response; retrying');
    return 'retry';
  }

  private logDefinitive(orderId: string, op: string, r: GatewayResult): void {
    this.options.logger.warn({ order_id: orderId, op, result: r }, 'gateway refused the operation');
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
