// Reservation expiry loop (REQ-INV-4). Polls the database (an indexed query on active
// reservations) every `intervalMs`, so an expired reservation is released well within 2 s, and the
// schedule lives entirely in the database: after a restart the first sweep catches up.

import type { InventoryStore } from './store.js';

export interface ExpiryLogger {
  warn(obj: object, msg?: string): void;
}

export class ExpirySweeper {
  private stopped = true;
  private loop: Promise<void> | null = null;
  private timer: NodeJS.Timeout | null = null;
  private wake: (() => void) | null = null;

  constructor(
    private readonly store: InventoryStore,
    private readonly onExpired: () => void,
    private readonly logger: ExpiryLogger,
    private readonly intervalMs = 200,
  ) {}

  start(): void {
    if (this.loop) return;
    this.stopped = false;
    this.loop = this.run();
  }

  async stop(): Promise<void> {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    this.wake?.();
    await this.loop;
    this.loop = null;
  }

  private async run(): Promise<void> {
    while (!this.stopped) {
      try {
        for (;;) {
          const n = await this.store.expireDue(new Date());
          if (n > 0) this.onExpired();
          if (n < 200 || this.stopped) break;
        }
      } catch (err) {
        if (!this.stopped) this.logger.warn({ err }, 'expiry sweep failed');
      }
      if (this.stopped) break;
      await new Promise<void>((resolve) => {
        this.wake = resolve;
        this.timer = setTimeout(resolve, this.intervalMs);
      });
      this.wake = null;
    }
  }
}
