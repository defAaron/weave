// Wires config, database, HTTP server, outbox publisher, and expiry sweep together (alt-b).

import type { FastifyInstance } from 'fastify';
import type pg from 'pg';
import { buildApp } from './app.js';
import type { Config } from './config.js';
import { createPool, ensureSchema } from './db.js';
import { ExpirySweep } from './expiry.js';
import { OutboxPublisher } from './outbox.js';
import { InventoryStore } from './store.js';

export interface RunningService {
  app: FastifyInstance;
  pool: pg.Pool;
  store: InventoryStore;
  url: string;
  ready: Promise<void>;
  stop(): Promise<void>;
}

export interface ServiceOptions {
  logLevel?: string | false;
  host?: string;
}

export async function startService(config: Config, options: ServiceOptions = {}): Promise<RunningService> {
  let ready = false;
  let stopping = false;
  let onPoolError: (err: Error) => void = () => undefined;
  const pool = createPool(config.databaseUrl, (err) => onPoolError(err));
  const store = new InventoryStore(pool, config.reservationTtlMs);
  let publisher: OutboxPublisher | null = null;
  const notify = () => publisher?.notify();
  const sweep = new ExpirySweep(store, notify, { warn: (o, m) => app.log.warn(o, m) });
  const app = buildApp({ store, sweep, isReady: () => ready, onOutboxWrite: notify, logLevel: options.logLevel ?? 'info' });
  onPoolError = (err) => app.log.warn({ err }, 'idle database client error');
  publisher = new OutboxPublisher(pool, { eventDeliveryUrl: config.eventDeliveryUrl, logger: app.log });

  await app.listen({ port: config.port, host: options.host ?? '0.0.0.0' });
  const address = app.server.address();
  const port = typeof address === 'object' && address !== null ? address.port : config.port;

  const readyPromise = (async () => {
    while (!stopping) {
      try {
        await ensureSchema(pool);
        break;
      } catch (err) {
        app.log.warn({ err }, 'database not ready; retrying');
        await new Promise((r) => setTimeout(r, 500));
      }
    }
    if (stopping) return;
    ready = true;
    publisher!.start();
    sweep.start();
    app.log.info({ reservationTtlMs: config.reservationTtlMs }, 'inventory-service ready');
  })();

  return {
    app,
    pool,
    store,
    url: `http://127.0.0.1:${port}`,
    ready: readyPromise,
    async stop() {
      stopping = true;
      await app.close();
      await sweep.stop();
      await publisher!.stop();
      await readyPromise.catch(() => undefined);
      await pool.end();
    },
  };
}
