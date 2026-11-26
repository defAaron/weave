// Wires config, database, HTTP server, and outbox publisher together. Used by index.ts and by the
// integration tests (which run the service in-process).

import type { FastifyInstance } from 'fastify';
import type pg from 'pg';
import type { Config } from './config.js';
import { createPool, ensureSchema } from './db.js';
import { buildApp } from './app.js';
import { OutboxPublisher } from './outbox.js';
import { OrderStore } from './store.js';

export interface RunningService {
  app: FastifyInstance;
  pool: pg.Pool;
  store: OrderStore;
  publisher: OutboxPublisher;
  /** Base URL the server listens on, e.g. http://127.0.0.1:8081. */
  url: string;
  /** Resolves once the schema exists and the outbox publisher runs. */
  ready: Promise<void>;
  stop(): Promise<void>;
}

export interface ServiceOptions {
  logLevel?: string | false;
  publisherPollIntervalMs?: number;
}

const SCHEMA_RETRY_MS = 1000;

export async function startService(
  config: Config,
  options: ServiceOptions = {},
): Promise<RunningService> {
  let ready = false;
  let stopping = false;
  const logLevel = options.logLevel ?? config.logLevel;

  // The pool is created first so the app can log its errors; the logger comes from Fastify.
  let logError: (err: Error) => void = () => undefined;
  const pool = createPool(config.databaseUrl, (err) => logError(err));
  const store = new OrderStore(pool);

  let publisher: OutboxPublisher | null = null;
  const app = buildApp({
    store,
    onOutboxWrite: () => publisher?.notify(),
    isReady: () => ready,
    logLevel,
    transportToken: config.transportToken,
  });
  logError = (err) => app.log.warn({ err }, 'idle database client error');

  publisher = new OutboxPublisher(store, {
    eventDeliveryUrl: config.eventDeliveryUrl,
    logger: app.log,
    pollIntervalMs: options.publisherPollIntervalMs,
  });

  await app.listen({ port: config.port, host: config.host });
  const address = app.server.address();
  const port = typeof address === 'object' && address !== null ? address.port : config.port;
  const host = config.host === '0.0.0.0' || config.host === '::' ? '127.0.0.1' : config.host;

  // Serve /healthz (503) while the database is unreachable; create the schema once it is.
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
    app.log.info('order-service ready');
  })();

  return {
    app,
    pool,
    store,
    publisher,
    url: `http://${host}:${port}`,
    ready: readyPromise,
    async stop() {
      stopping = true;
      await app.close();
      await publisher!.stop();
      await readyPromise.catch(() => undefined);
      await pool.end();
    },
  };
}
