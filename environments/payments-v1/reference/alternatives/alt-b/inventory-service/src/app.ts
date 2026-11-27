// HTTP API of inventory-service (§5.1), alt-b.

import type { FastifyInstance } from 'fastify';
import type { ExpirySweep } from './expiry.js';
import { createHttpApp } from './http.js';
import { isSku, parseEvent, parseStockBody } from './rules.js';
import type { InventoryStore } from './store.js';

export interface AppDeps {
  store: InventoryStore;
  sweep: ExpirySweep;
  isReady: () => boolean;
  onOutboxWrite: () => void;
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

  app.post('/admin/stock', async (req, reply) => {
    const input = parseStockBody(req.body);
    if (typeof input === 'string') return reply.code(400).send({ error: input });
    return deps.store.setStock(input.sku, input.quantity);
  });

  app.get<{ Params: { sku: string } }>('/stock/:sku', async (req, reply) => {
    const sku = req.params.sku;
    if (!isSku(sku)) return reply.code(404).send({ error: 'unknown sku' });
    await deps.sweep.expireSku(sku); // on-access expiry
    const s = await deps.store.getStock(sku);
    if (s === null) return reply.code(404).send({ error: 'unknown sku' });
    return s;
  });

  app.post('/events', async (req) => {
    // alt-b acknowledges every body it cannot use (not an envelope, unknown type, no order id).
    const ev = parseEvent(req.body);
    if (ev === null) return { status: 'ignored' };
    const now = new Date();
    let result: 'applied' | 'duplicate' | 'ignored';
    switch (ev.type) {
      case 'OrderPlaced':
        result = await deps.store.orderPlaced(ev.orderId, ev.payload, now);
        break;
      case 'StockCommitRequested':
        result = await deps.store.commitRequested(ev.orderId, ev.payload, now);
        break;
      case 'OrderCancelled':
        result = await deps.store.orderCancelled(ev.orderId, now);
        break;
      default:
        result = 'ignored';
    }
    // 2xx only after the handler's transaction committed (REQ-EVT-8).
    if (result === 'applied') deps.onOutboxWrite();
    return { status: result };
  });

  return app;
}
