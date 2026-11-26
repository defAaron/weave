// Wires config, database, HTTP server, outbox publisher, and payment worker together.

import type { FastifyInstance } from 'fastify';
import type pg from 'pg';
import { buildApp } from './app.js';
import type { Config } from './config.js';
import { createPool, ensureSchema } from './db.js';
import { GatewayClient } from './gateway.js';
import { OutboxPublisher } from './outbox.js';
import { PaymentStore } from './store.js';
import { PaymentWorker } from './worker.js';

export interface RunningService {
  app: FastifyInstance;
  pool: pg.Pool;
  store: PaymentStore;
  worker: PaymentWorker;
  url: string;
  ready: Promise<void>;
  stop(): Promise<void>;
}

export interface ServiceOptions {
  logLevel?: string | false;
  host?: string;
}

const SCHEMA_RETRY_MS = 500;

export async function startService(config: Config, options: ServiceOptions = {}): Promise<RunningService> {
  let ready = false;
  let stopping = false;
  let logWarn: (err: Error) => void = () => undefined;
  const pool = createPool(config.databaseUrl, (err) => logWarn(err));
  const store = new PaymentStore(pool);
  const gateway = new GatewayClient(config.gatewayUrl, config.gatewayTimeoutMs);

  let publisher: OutboxPublisher | null = null;
  let worker: PaymentWorker | null = null;
  const app = buildApp({
    store,
    isReady: () => ready,
    kick: (id) => worker?.kick(id),
    paymentDeadlineMs: config.paymentDeadlineMs,
    logLevel: options.logLevel ?? 'info',
  });
  logWarn = (err) => app.log.warn({ err }, 'idle database client error');
  publisher = new OutboxPublisher(pool, { eventDeliveryUrl: config.eventDeliveryUrl, logger: app.log });
  worker = new PaymentWorker(store, gateway, { logger: app.log, onOutboxWrite: () => publisher?.notify() });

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
        await new Promise((r) => setTimeout(r, SCHEMA_RETRY_MS));
      }
    }
    if (stopping) return;
    ready = true;
    publisher!.start();
    worker!.start();
    app.log.info(
      { gatewayTimeoutMs: config.gatewayTimeoutMs, paymentDeadlineMs: config.paymentDeadlineMs },
      'payment-service ready',
    );
  })();

  return {
    app,
    pool,
    store,
    worker,
    url: `http://127.0.0.1:${port}`,
    ready: readyPromise,
    async stop() {
      stopping = true;
      await app.close();
      await worker!.stop();
      await publisher!.stop();
      await readyPromise.catch(() => undefined);
      await pool.end();
    },
  };
}
