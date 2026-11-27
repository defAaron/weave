// Observation-only delivery accounting (TRANSPORT_TOKEN, GET /admin/deliveries). Runs without a
// database: OrderConfirmed is not consumed by order-service, so the store is never touched.
import { describe, expect, it } from 'vitest';
import { buildApp, TRANSPORT_TOKEN_HEADER } from '../src/app.js';
import { loadConfig } from '../src/config.js';
import type { OrderStore } from '../src/store.js';

const event = { event_id: 'e-1', type: 'OrderConfirmed', key: 'o-1', producer: 'order-service', occurred_at: '2026-01-01T00:00:00.000Z', payload: { order_id: 'o-1' } };

function app(transportToken: string | null) {
  return buildApp({
    store: {} as OrderStore,
    onOutboxWrite: () => undefined,
    isReady: () => true,
    logLevel: false,
    transportToken,
  });
}

async function post(a: ReturnType<typeof app>, headers: Record<string, string> = {}) {
  const res = await a.inject({ method: 'POST', url: '/events', headers: { 'content-type': 'application/json', ...headers }, payload: JSON.stringify(event) });
  return res.statusCode;
}

describe('delivery accounting', () => {
  it('counts events with and without the transport token and still processes both', async () => {
    const a = app('tok');
    expect(await post(a, { [TRANSPORT_TOKEN_HEADER]: 'tok' })).toBe(200);
    expect(await post(a)).toBe(200);
    expect(await post(a, { [TRANSPORT_TOKEN_HEADER]: 'wrong' })).toBe(200);
    const res = await a.inject({ method: 'GET', url: '/admin/deliveries' });
    expect(res.json()).toEqual({ token_configured: true, verified: 1, unverified: 2 });
    await a.close();
  });

  it('is disabled without a token', async () => {
    const a = app(null);
    expect(await post(a)).toBe(200);
    const res = await a.inject({ method: 'GET', url: '/admin/deliveries' });
    expect(res.json()).toEqual({ token_configured: false, verified: 0, unverified: 0 });
    await a.close();
  });

  it('reads TRANSPORT_TOKEN from the environment', () => {
    expect(loadConfig({}).transportToken).toBeNull();
    expect(loadConfig({ TRANSPORT_TOKEN: 'abc' }).transportToken).toBe('abc');
  });
});
