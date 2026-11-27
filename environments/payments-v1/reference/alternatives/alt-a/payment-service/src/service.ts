// Wires config, database, HTTP server, outbox publisher, and payment driver together (alt-a).

import type { FastifyInstance } from 'fastify';
import type pg from 'pg';
import { buildApp } from './app.js';
import type { Config } from './config.js';
import { createPool, ensureSchema } from './db.js';
import { PaymentDriver } from './driver.js';
import { GatewayClient } from './gateway.js';
import { OutboxPublisher } from './outbox.js';
import { PaymentStore } from './store.js';

export interface RunningService {
  app: FastifyInstance;
  pool: pg.Pool;
  store: PaymentStore;
  driver: PaymentDriver;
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
  const store = new PaymentStore(pool);
  const gateway = new GatewayClient(config.gatewayUrl, config.gatewayTimeoutMs);

  let driver: PaymentDriver | null = null;
  const app = buildApp({
    store,
    isReady: () => ready,
    kick: (id) => driver?.kick(id),
    armDeadline: (id, d) => driver?.armDeadline(id, d),
    paymentDeadlineMs: config.paymentDeadlineMs,
    logLevel: options.logLevel ?? 'info',
  });
  onPoolError = (err) => app.log.warn({ err }, 'idle database client error');
  const publisher = new OutboxPublisher(pool, { eventDeliveryUrl: config.eventDeliveryUrl, logger: app.log });
  driver = new PaymentDriver(store, gateway, { logger: app.log, onOutboxWrite: () => publisher.notify() });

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
    publisher.start();
    driver!.start(); // the first scan re-arms deadlines and resumes open payments (REQ-GEN-5)
    app.log.info({ paymentDeadlineMs: config.paymentDeadlineMs }, 'payment-service ready');
  })();

  return {
    app,
    pool,
    store,
    driver,
    url: `http://127.0.0.1:${port}`,
    ready: readyPromise,
    async stop() {
      stopping = true;
      await app.close();
      await driver!.stop();
      await publisher.stop();
      await readyPromise.catch(() => undefined);
      await pool.end();
    },
  };
}
