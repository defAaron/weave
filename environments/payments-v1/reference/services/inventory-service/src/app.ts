// HTTP API of inventory-service (§5.1).

import type { FastifyInstance } from 'fastify';
import { createHttpApp } from './http.js';
import { isConsumedType, isValidSku, parseIncomingEvent, validateStockBody } from './rules.js';
import type { InventoryStore } from './store.js';

export interface AppDeps {
  store: InventoryStore;
  isReady: () => boolean;
  /** Called after a transaction that may have written outbox rows has committed. */
  onOutboxWrite: () => void;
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

  app.post('/admin/stock', async (req, reply) => {
    const input = validateStockBody(req.body);
    if (!input.ok) return reply.code(400).send({ error: input.error });
    return reply.code(200).send(await deps.store.setStock(input.value.sku, input.value.quantity));
  });

  app.get<{ Params: { sku: string } }>('/stock/:sku', async (req, reply) => {
    const sku = req.params.sku;
    const record = isValidSku(sku) ? await deps.store.getStock(sku) : null;
    if (record === null) return reply.code(404).send({ error: 'not_found' });
    return record;
  });

  app.post('/events', async (req, reply) => {
    const event = parseIncomingEvent(req.body);
    if (event === null) return reply.code(400).send({ error: 'body is not an event envelope' });
    if (!isConsumedType(event.type)) return reply.code(200).send({ status: 'ignored' });
    // Acknowledged only after the transaction committed (REQ-EVT-8).
    const result = await deps.store.handle(event);
    if (result === 'applied') deps.onOutboxWrite();
    return reply.code(200).send({ status: result });
  });

  return app;
}
