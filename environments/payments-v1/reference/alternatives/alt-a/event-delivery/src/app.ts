// HTTP API of event-delivery (§4.1), alt-a.

import type { FastifyInstance } from 'fastify';
import type { Acceptor } from './acceptor.js';
import { checkEnvelope } from './envelope.js';
import { createHttpApp } from './http.js';
import type { DeliveryStore } from './store.js';

export interface AppDeps {
  store: DeliveryStore;
  acceptor: Acceptor;
  isReady: () => boolean;
  logLevel: string | false;
}

export function buildApp(deps: AppDeps): FastifyInstance {
  const app = createHttpApp(deps.logLevel);

  app.addHook('onRequest', async (req, reply) => {
    if (!deps.isReady() && req.url !== '/healthz') return reply.code(503).send({ error: 'starting' });
  });

  app.get('/healthz', async (_req, reply) => {
    if (!deps.isReady()) return reply.code(503).send({ ok: false });
    try {
      await deps.store.ping();
      return { ok: true };
    } catch {
      return reply.code(503).send({ ok: false });
    }
  });

  app.post('/publish', async (req, reply) => {
    const env = checkEnvelope(req.body);
    if (typeof env === 'string') return reply.code(400).send({ error: env });
    // Resolves only after the batch holding this envelope committed (REQ-DEL-1, REQ-DEL-2).
    const fresh = await deps.acceptor.submit(env);
    return reply.code(202).send({ accepted: true, duplicate: !fresh });
  });

  app.get('/admin/pending', async () => ({ pending: await deps.store.pendingCount() }));

  return app;
}
