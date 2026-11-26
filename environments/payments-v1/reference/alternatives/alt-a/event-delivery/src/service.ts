// Wires config, database, HTTP server, group-commit writer, and scheduler together (alt-a).

import type { FastifyInstance } from 'fastify';
import type pg from 'pg';
import { Acceptor } from './acceptor.js';
import { buildApp } from './app.js';
import type { Config } from './config.js';
import { createPool, ensureSchema } from './db.js';
import { Scheduler } from './scheduler.js';
import { DeliveryStore } from './store.js';

export interface RunningService {
  app: FastifyInstance;
  pool: pg.Pool;
  store: DeliveryStore;
  scheduler: Scheduler;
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
  const store = new DeliveryStore(pool);
  let scheduler: Scheduler;
  const acceptor = new Acceptor(store, (ds) => scheduler.add(ds), {
    warn: (obj, msg) => app.log.warn(obj, msg),
  });
  const app = buildApp({ store, acceptor, isReady: () => ready, logLevel: options.logLevel ?? 'info' });
  onPoolError = (err) => app.log.warn({ err }, 'idle database client error');
  scheduler = new Scheduler(store, { transportUrl: config.transportUrl, logger: app.log });

  await app.listen({ port: config.port, host: options.host ?? '0.0.0.0' });
  const address = app.server.address();
  const port = typeof address === 'object' && address !== null ? address.port : config.port;

  // Not ready (503) until the schema exists and every pending delivery is back in the scheduler.
  const readyPromise = (async () => {
    while (!stopping) {
      try {
        await ensureSchema(pool);
        const pending = await store.loadPending();
        acceptor.setHighWater(await store.highestPosition());
        scheduler.add(pending);
        app.log.info({ resumed: pending.length }, 'event-delivery ready');
        ready = true;
        return;
      } catch (err) {
        app.log.warn({ err }, 'startup failed; retrying');
        await new Promise((r) => setTimeout(r, 500));
      }
    }
  })();

  return {
    app,
    pool,
    store,
    scheduler,
    url: `http://127.0.0.1:${port}`,
    ready: readyPromise,
    async stop() {
      stopping = true;
      acceptor.stop();
      await app.close();
      await scheduler.stop();
      await readyPromise.catch(() => undefined);
      await pool.end();
    },
  };
}
