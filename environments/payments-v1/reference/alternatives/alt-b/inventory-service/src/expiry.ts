// Reservation expiry (REQ-INV-4), alt-b: a scheduled sweep every 500 ms over the database (the
// schedule lives in `holds.expires_at`, so the first sweep after a restart catches up), plus
// on-access expiry of a SKU's due holds whenever its stock is read.

import type { InventoryStore } from './store.js';

export interface SweepLogger {
  warn(obj: object, msg?: string): void;
}

export class ExpirySweep {
  private timer: NodeJS.Timeout | null = null;
  private running: Promise<void> | null = null;
  private stopped = true;

  constructor(
    private readonly store: InventoryStore,
    private readonly onExpired: () => void,
    private readonly logger: SweepLogger,
    private readonly everyMs = 500,
  ) {}

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.schedule(0);
  }

  async stop(): Promise<void> {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    await this.running;
  }

  /** Expires due holds of one SKU now (on-access path); errors are left to the next sweep. */
  async expireSku(sku: string): Promise<void> {
    try {
      if ((await this.store.expireDue(new Date(), sku)) > 0) this.onExpired();
    } catch (err) {
      this.logger.warn({ err, sku }, 'on-access expiry failed');
    }
  }

  private schedule(ms: number): void {
    this.timer = setTimeout(() => {
      this.running = this.sweep().finally(() => {
        this.running = null;
        if (!this.stopped) this.schedule(this.everyMs);
      });
    }, ms);
  }

  private async sweep(): Promise<void> {
    try {
      if ((await this.store.expireDue(new Date())) > 0) this.onExpired();
    } catch (err) {
      if (!this.stopped) this.logger.warn({ err }, 'expiry sweep failed');
    }
  }
}
