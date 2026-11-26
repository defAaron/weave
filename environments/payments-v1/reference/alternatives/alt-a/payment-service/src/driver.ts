// Drives payments through the gateway (alt-a).
//
// - One driver per open order; it re-reads the row before every step and makes at most one gateway
//   call per step, so a SIGKILL only repeats a call with the same Idempotency-Key (REQ-PAY-1/2/3).
// - Deadlines are enforced by one in-memory timer per payment, armed on first receipt and re-armed
//   from the database at startup and by the periodic scan, so a hung authorization cannot delay
//   PaymentFailed (deadline_exceeded). The driver also checks the deadline before every capture.

import type { GatewayClient, GatewayResult } from './gateway.js';
import { gatewayKey, retryDelayMs, type PaymentRow } from './machine.js';
import type { PaymentStore } from './store.js';

export interface DriverLogger {
  info(obj: object, msg?: string): void;
  warn(obj: object, msg?: string): void;
  error(obj: object, msg?: string): void;
}

export interface DriverOptions {
  logger: DriverLogger;
  onOutboxWrite: () => void;
  scanIntervalMs?: number;
}

type StepResult = 'next' | 'retry' | 'retry_now' | 'stop';

export class PaymentDriver {
  private readonly active = new Set<string>();
  private readonly tasks = new Set<Promise<void>>();
  private readonly timers = new Map<string, NodeJS.Timeout>();
  private stopped = true;
  private scan: Promise<void> | null = null;
  private wakeScan: (() => void) | null = null;

  constructor(
    private readonly store: PaymentStore,
    private readonly gateway: GatewayClient,
    private readonly options: DriverOptions,
  ) {}

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.scan = this.scanLoop();
  }

  async stop(): Promise<void> {
    this.stopped = true;
    for (const t of this.timers.values()) clearTimeout(t);
    this.timers.clear();
    this.wakeScan?.();
    await this.scan;
    await Promise.allSettled([...this.tasks]);
  }

  /** Ensures a driver runs for the order. */
  kick(orderId: string): void {
    if (this.stopped || this.active.has(orderId)) return;
    this.active.add(orderId);
    const t = this.run(orderId)
      .catch((err) => this.options.logger.error({ err, order_id: orderId }, 'payment driver crashed'))
      .finally(() => {
        this.active.delete(orderId);
        this.tasks.delete(t);
      });
    this.tasks.add(t);
  }

  /** Arms (or re-arms) the deadline timer of a payment. */
  armDeadline(orderId: string, deadline: Date): void {
    if (this.stopped) return;
    const prev = this.timers.get(orderId);
    if (prev) clearTimeout(prev);
    const ms = Math.max(0, deadline.getTime() - Date.now()) + 2;
    this.timers.set(orderId, setTimeout(() => void this.onDeadline(orderId, deadline), ms));
  }

  private async onDeadline(orderId: string, deadline: Date): Promise<void> {
    this.timers.delete(orderId);
    if (this.stopped) return;
    try {
      if (await this.store.failDeadline(orderId, new Date())) {
        this.options.onOutboxWrite();
        this.kick(orderId);
      }
    } catch (err) {
      this.options.logger.warn({ err, order_id: orderId }, 'deadline check failed; retrying');
      setTimeout(() => this.armDeadline(orderId, deadline), 200);
    }
  }

  private async scanLoop(): Promise<void> {
    while (!this.stopped) {
      try {
        for (const { orderId, deadline } of await this.store.deadlineCandidates()) {
          if (!this.timers.has(orderId)) this.armDeadline(orderId, deadline);
        }
        for (const id of await this.store.openOrders()) this.kick(id);
      } catch (err) {
        if (!this.stopped) this.options.logger.warn({ err }, 'payment scan failed');
      }
      await new Promise<void>((resolve) => {
        const t = setTimeout(resolve, this.options.scanIntervalMs ?? 3000);
        this.wakeScan = () => {
          clearTimeout(t);
          resolve();
        };
      });
      this.wakeScan = null;
    }
  }

  private async run(orderId: string): Promise<void> {
    let failures = 0;
    while (!this.stopped) {
      let result: StepResult;
      try {
        const row = await this.store.get(orderId);
        if (row === null) return;
        result = await this.step(row);
      } catch (err) {
        this.options.logger.warn({ err, order_id: orderId }, 'payment step failed; retrying');
        await this.pause(500);
        continue;
      }
      if (result === 'stop') return;
      if (result === 'next') {
        failures = 0;
        continue;
      }
      failures++;
      await this.pause(retryDelayMs(failures, result === 'retry_now'));
    }
  }

  private async step(row: PaymentRow): Promise<StepResult> {
    const id = row.order_id;
    const now = new Date();
    const pastDeadline = row.deadline_at !== null && now.getTime() >= row.deadline_at.getTime();
    switch (row.phase) {
      case 'new':
        if (row.cancelled) return 'stop';
        if (pastDeadline) {
          if (await this.store.failDeadline(id, now)) this.options.onOutboxWrite();
          return 'next';
        }
        await this.store.beginAuthorize(id, now);
        return 'next';

      case 'authorizing': {
        const r = await this.gateway.authorize(id, gatewayKey(id, 'authorize'), row.amount_minor!, row.currency!);
        if (r.kind === 'ok' && typeof r.body.authorization_id === 'string') {
          await this.store.authorized(id, r.body.authorization_id, new Date());
          return 'next';
        }
        if (r.kind === 'declined' || r.kind === 'conflict' || r.kind === 'rejected') {
          if (r.kind !== 'declined') this.refused(id, 'authorize', r);
          if (await this.store.authRefused(id, r.kind === 'declined', new Date())) this.options.onOutboxWrite();
          return 'next';
        }
        return this.uncertain(id, 'authorize', r);
      }

      case 'authorized':
        if (row.cancelled || row.failure !== null) {
          await this.store.voidInstead(id, now);
          return 'next';
        }
        if (pastDeadline) {
          if (await this.store.failDeadline(id, now)) this.options.onOutboxWrite();
          return 'next';
        }
        await this.store.startCapture(id, now);
        return 'next';

      case 'capturing': {
        const r = await this.gateway.capture(row.authorization_id!, gatewayKey(id, 'capture'));
        if (r.kind === 'ok' && typeof r.body.capture_id === 'string') {
          if (await this.store.captured(id, r.body.capture_id, new Date())) this.options.onOutboxWrite();
          return 'next';
        }
        if (r.kind === 'declined' || r.kind === 'conflict' || r.kind === 'rejected') {
          this.refused(id, 'capture', r);
          if (await this.store.captureRefused(id, new Date())) this.options.onOutboxWrite();
          return 'next';
        }
        return this.uncertain(id, 'capture', r);
      }

      case 'voiding': {
        const r = await this.gateway.void(row.authorization_id!, gatewayKey(id, 'void'));
        if (r.kind === 'ok') {
          await this.store.voidResult(id, true, new Date());
          return 'next';
        }
        if (r.kind === 'declined' || r.kind === 'conflict' || r.kind === 'rejected') {
          this.refused(id, 'void', r);
          await this.store.voidResult(id, false, new Date());
          return 'next';
        }
        return this.uncertain(id, 'void', r);
      }

      case 'refunding': {
        const r = await this.gateway.refund(row.capture_id!, gatewayKey(id, 'refund'));
        if (r.kind === 'ok') {
          const refundId = typeof r.body.refund_id === 'string' ? r.body.refund_id : null;
          await this.store.refundResult(id, refundId, true, new Date());
          return 'next';
        }
        if (r.kind === 'declined' || r.kind === 'conflict' || r.kind === 'rejected') {
          this.refused(id, 'refund', r);
          await this.store.refundResult(id, null, false, new Date());
          return 'next';
        }
        return this.uncertain(id, 'refund', r);
      }

      default:
        return 'stop';
    }
  }

  private uncertain(orderId: string, op: string, r: GatewayResult): StepResult {
    const timedOut = r.kind === 'uncertain' && r.timedOut;
    this.options.logger.info({ order_id: orderId, op, result: r }, 'gateway result uncertain; retrying same key');
    return timedOut ? 'retry_now' : 'retry';
  }

  private refused(orderId: string, op: string, r: GatewayResult): void {
    this.options.logger.warn({ order_id: orderId, op, result: r }, 'gateway refused the operation');
  }

  private pause(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, this.stopped ? 0 : ms));
  }
}
