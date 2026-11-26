// HTTP API of payment-service (§6.1), alt-a.

import type { FastifyInstance } from 'fastify';
import { createHttpApp } from './http.js';
import { OPEN_PHASES, requestedAmount, statusOf } from './machine.js';
import type { PaymentStore } from './store.js';

export interface AppDeps {
  store: PaymentStore;
  isReady: () => boolean;
  kick: (orderId: string) => void;
  armDeadline: (orderId: string, deadline: Date) => void;
  paymentDeadlineMs: number;
  logLevel: string | false;
}

function obj(v: unknown): Record<string, unknown> | null {
  return typeof v === 'object' && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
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

  app.get<{ Params: { order_id: string } }>('/payments/:order_id', async (req, reply) => {
    const row = await deps.store.get(req.params.order_id);
    if (row === null || row.phase === 'tombstone') return reply.code(404).send({ error: 'not_found' });
    return {
      order_id: row.order_id,
      status: statusOf(row.phase),
      payment_id: row.capture_id,
      amount_minor: row.amount_minor,
      currency: row.currency,
    };
  });

  app.post('/events', async (req, reply) => {
    const body = obj(req.body);
    if (body === null || typeof body.event_id !== 'string' || typeof body.type !== 'string') {
      return reply.code(400).send({ error: 'not an event envelope' });
    }
    const payload = obj(body.payload) ?? {};
    const orderId =
      typeof payload.order_id === 'string' && payload.order_id !== ''
        ? payload.order_id
        : typeof body.key === 'string' && body.key !== ''
          ? body.key
          : null;
    if (orderId === null) return { status: 'ignored' };
    const now = new Date();
    // Acknowledged only after the statement below committed (REQ-EVT-8).
    if (body.type === 'PaymentRequested') {
      const amount = requestedAmount(payload);
      if (amount === null) return { status: 'ignored' };
      const r = await deps.store.receiveRequest(orderId, amount.amount, amount.currency, deps.paymentDeadlineMs, now);
      if (r === 'started') {
        deps.armDeadline(orderId, new Date(now.getTime() + deps.paymentDeadlineMs));
        deps.kick(orderId);
      }
      return { status: r };
    }
    if (body.type === 'OrderCancelled') {
      const phase = await deps.store.receiveCancel(orderId, now);
      if (phase !== null && OPEN_PHASES.includes(phase)) deps.kick(orderId);
      return { status: phase === null ? 'duplicate' : 'applied' };
    }
    return { status: 'ignored' };
  });

  return app;
}
