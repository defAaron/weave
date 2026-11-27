// HTTP API: legacy order API (§9.1), event consumer (§3.3), health, and test-only admin endpoints.

import Fastify, { LogController, type FastifyInstance } from 'fastify';
import { parseIncomingEvent, isConsumedEventType } from './events.js';
import { legacyStatus } from './saga.js';
import type { OrderRecord, OrderStore } from './store.js';
import { validateCreateOrder, validateIdempotencyKey } from './validation.js';

export interface AppDeps {
  store: OrderStore;
  /** Called after a transaction that wrote outbox rows has committed. */
  onOutboxWrite: () => void;
  /** True once the schema exists; until then every route except /healthz answers 503. */
  isReady: () => boolean;
  /** Log level, or false to disable logging. */
  logLevel: string | false;
  /** Observation only: see Config.transportToken. Null disables delivery accounting. */
  transportToken?: string | null;
}

/** Header chaos-transport sets on forwarded deliveries (platform/chaos-transport). */
export const TRANSPORT_TOKEN_HEADER = 'x-chaos-transport-token';

function legacyView(order: OrderRecord) {
  return {
    order_id: order.order_id,
    customer_id: order.customer_id,
    sku: order.sku,
    quantity: order.quantity,
    amount_minor: order.amount_minor,
    currency: order.currency,
    status: legacyStatus(order.state),
    cancel_reason: order.state === 'CANCELLED' ? order.cancel_reason : null,
    created_at: order.created_at,
    updated_at: order.updated_at,
  };
}

function adminView(order: OrderRecord) {
  return {
    order_id: order.order_id,
    customer_id: order.customer_id,
    sku: order.sku,
    quantity: order.quantity,
    amount_minor: order.amount_minor,
    currency: order.currency,
    state: order.state,
    status: legacyStatus(order.state),
    cancel_reason: order.state === 'CANCELLED' ? order.cancel_reason : null,
    reservation_id: order.reservation_id,
    payment_id: order.payment_id,
    created_at: order.created_at,
    updated_at: order.updated_at,
  };
}

class BadRequest extends Error {
  readonly statusCode = 400;
}

function parseJsonBody(body: string): unknown {
  if (body.trim() === '') return undefined;
  try {
    return JSON.parse(body);
  } catch {
    throw new BadRequest('body is not valid JSON');
  }
}

export function buildApp(deps: AppDeps): FastifyInstance {
  const app = Fastify({
    logger: deps.logLevel === false ? false : { level: deps.logLevel },
    logController: new LogController({ disableRequestLogging: true }),
  });

  // Accept JSON regardless of content-type, and treat an empty body as no body (a bodyless
  // POST …/cancel must work even when the client sends content-type: application/json).
  app.removeContentTypeParser('application/json');
  for (const type of ['application/json', '*']) {
    app.addContentTypeParser(type, { parseAs: 'string' }, (_req, body, done) => {
      try {
        done(null, parseJsonBody(body as string));
      } catch (err) {
        done(err as Error, undefined);
      }
    });
  }

  app.setErrorHandler((err: Error & { statusCode?: number }, req, reply) => {
    const status = err.statusCode ?? 500;
    if (status >= 400 && status < 500) {
      return reply.code(status).send({ error: err.message || 'bad_request' });
    }
    req.log.error({ err }, 'request failed');
    return reply.code(500).send({ error: 'internal_error' });
  });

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

  // ---- Legacy API (§9.1) ----

  app.post('/v1/orders', async (req, reply) => {
    const key = validateIdempotencyKey(req.headers['idempotency-key']);
    if (!key.ok) return reply.code(400).send({ error: key.error });
    const input = validateCreateOrder(req.body);
    if (!input.ok) return reply.code(400).send({ error: input.error });

    const result = await deps.store.createOrder(input.value, key.value);
    switch (result.kind) {
      case 'created':
        deps.onOutboxWrite();
        return reply.code(201).send({ order_id: result.order.order_id, status: 'PENDING' });
      case 'replayed':
        return reply
          .code(200)
          .send({ order_id: result.order.order_id, status: legacyStatus(result.order.state) });
      case 'key_conflict':
        return reply.code(409).send({ error: 'idempotency_key_reused' });
    }
  });

  app.get<{ Params: { order_id: string } }>('/v1/orders/:order_id', async (req, reply) => {
    const order = await deps.store.getOrder(req.params.order_id);
    if (order === null) return reply.code(404).send({ error: 'not_found' });
    return legacyView(order);
  });

  app.post<{ Params: { order_id: string } }>('/v1/orders/:order_id/cancel', async (req, reply) => {
    const result = await deps.store.cancelOrder(req.params.order_id);
    switch (result.kind) {
      case 'not_found':
        return reply.code(404).send({ error: 'not_found' });
      case 'not_cancellable':
        return reply.code(409).send({ error: 'not_cancellable' });
      case 'cancelled':
        deps.onOutboxWrite();
        return reply.code(200).send({ order_id: result.order.order_id, status: 'CANCELLED' });
    }
  });

  // ---- Event consumer (§3.3) ----

  // Observation only: count deliveries that did (not) traverse chaos-transport. Every event is
  // processed exactly as before; the counts are exposed on GET /admin/deliveries.
  const deliveries = { verified: 0, unverified: 0 };
  app.post('/events', async (req, reply) => {
    if (deps.transportToken) {
      const got = req.headers[TRANSPORT_TOKEN_HEADER];
      if (got === deps.transportToken) deliveries.verified++;
      else deliveries.unverified++;
    }
    const event = parseIncomingEvent(req.body);
    if (event === null) return reply.code(400).send({ error: 'body is not an event envelope' });
    // Types not routed to order-service are acknowledged and ignored without touching state.
    if (!isConsumedEventType(event.type) || event.order_id === null) {
      return reply.code(200).send({ status: 'ignored' });
    }
    // The response is sent only after the transaction has committed (REQ-EVT-8).
    const result = await deps.store.applyEvent(event);
    if (result === 'applied') deps.onOutboxWrite();
    return reply.code(200).send({ status: result });
  });

  // ---- Test-only admin endpoints (used by tests and the grader; not part of the legacy API) ----

  app.get('/admin/orders', async () => {
    const orders = await deps.store.listOrders();
    return { orders: orders.map(adminView) };
  });

  app.get('/admin/deliveries', async () => ({
    token_configured: Boolean(deps.transportToken),
    ...deliveries,
  }));

  app.get('/admin/outbox', async () => {
    return { pending: await deps.store.pendingOutboxCount() };
  });

  return app;
}
