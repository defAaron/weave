// HTTP API of payment-service (§6.1).

import type { FastifyInstance } from 'fastify';
import { createHttpApp } from './http.js';
import { paymentRequestLine, paymentStatus } from './machine.js';
import type { PaymentStore } from './store.js';

export interface AppDeps {
  store: PaymentStore;
  isReady: () => boolean;
  /** Starts (or confirms) the driver of an order after its row changed. */
  kick: (orderId: string) => void;
  paymentDeadlineMs: number;
  logLevel: string | false;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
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

  app.get<{ Params: { order_id: string } }>('/payments/:order_id', async (req, reply) => {
    const row = await deps.store.get(req.params.order_id);
    if (row === null || !row.requested) return reply.code(404).send({ error: 'not_found' });
    return {
      order_id: row.order_id,
      status: paymentStatus(row),
      payment_id: row.capture_id,
      amount_minor: row.amount_minor,
      currency: row.currency,
    };
  });

  app.post('/events', async (req, reply) => {
    const body = req.body;
    if (!isPlainObject(body) || typeof body.event_id !== 'string' || body.event_id === '' ||
        typeof body.type !== 'string' || body.type === '') {
      return reply.code(400).send({ error: 'body is not an event envelope' });
    }
    const payload = isPlainObject(body.payload) ? body.payload : {};
    const orderId =
      typeof payload.order_id === 'string' && payload.order_id !== ''
        ? payload.order_id
        : typeof body.key === 'string' && body.key !== ''
          ? body.key
          : null;
    if (orderId === null || (body.type !== 'PaymentRequested' && body.type !== 'OrderCancelled')) {
      return reply.code(200).send({ status: 'ignored' });
    }
    const now = new Date();
    // Every effect below is committed before the 2xx is sent (REQ-EVT-8).
    await deps.store.recordInbox(body.event_id, body.type, orderId);
    if (body.type === 'PaymentRequested') {
      const line = paymentRequestLine(payload);
      if (line === null) {
        req.log.warn({ order_id: orderId }, 'PaymentRequested with an invalid amount or currency; ignored');
        return reply.code(200).send({ status: 'ignored' });
      }
      const first = await deps.store.receivePaymentRequested(
        orderId, line.amount_minor, line.currency, deps.paymentDeadlineMs, now,
      );
      if (first) deps.kick(orderId);
      return reply.code(200).send({ status: first ? 'applied' : 'duplicate' });
    }
    const work = await deps.store.receiveCancel(orderId, now);
    if (work) deps.kick(orderId);
    return reply.code(200).send({ status: 'applied' });
  });

  return app;
}
