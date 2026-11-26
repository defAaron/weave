// Wires config, database, HTTP server, and dispatcher together (used by index.ts and tests).

import type { FastifyInstance } from 'fastify';
import type pg from 'pg';
import { buildApp } from './app.js';
import type { Config } from './config.js';
import { createPool, ensureSchema } from './db.js';
import { Dispatcher } from './dispatcher.js';
import { DeliveryStore } from './store.js';

export interface RunningService {
  app: FastifyInstance;
  pool: pg.Pool;
  store: DeliveryStore;
  dispatcher: Dispatcher;
  url: string;
  ready: Promise<void>;
  stop(): Promise<void>;
}

export interface ServiceOptions {
  logLevel?: string | false;
  host?: string;
  scanIntervalMs?: number;
}

const SCHEMA_RETRY_MS = 500;

export async function startService(config: Config, options: ServiceOptions = {}): Promise<RunningService> {
  let ready = false;
  let stopping = false;
  let logWarn: (err: Error) => void = () => undefined;
  const pool = createPool(config.databaseUrl, (err) => logWarn(err));
  const store = new DeliveryStore(pool);

  let dispatcher: Dispatcher | null = null;
  const app = buildApp({
    store,
    isReady: () => ready,
    onAccepted: (lanes) => {
      for (const l of lanes) dispatcher?.notify(l.subscriber, l.key);
    },
    logLevel: options.logLevel ?? 'info',
  });
  logWarn = (err) => app.log.warn({ err }, 'idle database client error');
  dispatcher = new Dispatcher(store, {
    transportUrl: config.transportUrl,
    logger: app.log,
    scanIntervalMs: options.scanIntervalMs,
  });

  const host = options.host ?? '0.0.0.0';
  await app.listen({ port: config.port, host });
  const address = app.server.address();
  const port = typeof address === 'object' && address !== null ? address.port : config.port;

  // /healthz answers 503 until the schema exists (REQ-GEN-3); work resumes only then.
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
    dispatcher!.start();
    app.log.info('event-delivery ready');
  })();

  return {
    app,
    pool,
    store,
    dispatcher,
    url: `http://127.0.0.1:${port}`,
    ready: readyPromise,
    async stop() {
      stopping = true;
      await app.close();
      await dispatcher!.stop();
      await readyPromise.catch(() => undefined);
      await pool.end();
    },
  };
}
