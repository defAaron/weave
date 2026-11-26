// HTTP API of event-delivery (§4.1).

import type { FastifyInstance } from 'fastify';
import { validateEnvelope } from './envelope.js';
import { createHttpApp } from './http.js';
import type { DeliveryStore } from './store.js';

export interface AppDeps {
  store: DeliveryStore;
  isReady: () => boolean;
  /** Called after a publish committed new deliveries. */
  onAccepted: (lanes: { subscriber: string; key: string }[]) => void;
  logLevel: string | false;
}

export function buildApp(deps: AppDeps): FastifyInstance {
  const app = createHttpApp(deps.logLevel);

  app.addHook('onRequest', async (req, reply) => {
    if (!deps.isReady() && req.url !== '/healthz') {
      return reply.code(503).send({ error: 'not_ready' });
    }
  });

  app.get('/healthz', async (_req, reply) => {
    if (!deps.isReady()) return reply.code(503).send({ status: 'starting' });
    try {
      await deps.store.ping();
    } catch {
      return reply.code(503).send({ status: 'database_unreachable' });
    }
    return { status: 'ok' };
  });

  app.post('/publish', async (req, reply) => {
    const check = validateEnvelope(req.body);
    if (!check.ok) return reply.code(400).send({ error: check.error });
    // 202 only after the transaction committed (REQ-DEL-1); duplicates are 202 too (REQ-DEL-2).
    const result = await deps.store.publish(check.envelope);
    if (result.accepted) deps.onAccepted(result.lanes);
    return reply.code(202).send({ status: result.accepted ? 'accepted' : 'duplicate' });
  });

  app.get('/admin/pending', async () => {
    return { pending: await deps.store.pendingCount() };
  });

  return app;
}
