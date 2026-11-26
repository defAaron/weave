import type { AddressInfo } from 'node:net';
import type { FastifyInstance } from 'fastify';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { buildApp, type LedgerEntry } from '../src/app.js';
import { mulberry32 } from '../src/prng.js';

let app: FastifyInstance;
let keySeq = 0;
const newKey = () => `key-${++keySeq}-${Math.random().toString(36).slice(2)}`;

beforeEach(async () => {
  app = buildApp();
  await app.ready();
});

afterEach(async () => {
  await app.close();
});

async function post(url: string, body?: unknown, key: string | null = newKey()) {
  const headers: Record<string, string> = {};
  if (key !== null) headers['idempotency-key'] = key;
  if (body !== undefined) headers['content-type'] = 'application/json';
  const res = await app.inject({
    method: 'POST',
    url,
    headers,
    payload: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: res.statusCode, body: res.body ? res.json() : undefined };
}

async function ledger(): Promise<LedgerEntry[]> {
  const res = await app.inject({ method: 'GET', url: '/admin/ledger' });
  return res.json().entries;
}

async function setFaults(faults: Record<string, unknown>) {
  const res = await app.inject({ method: 'POST', url: '/admin/faults', payload: faults });
  expect(res.statusCode).toBe(200);
}

const auth = (order_id = 'order-1', amount_minor = 1999, currency = 'EUR') => ({ order_id, amount_minor, currency });

async function authorize(body = auth(), key = newKey()) {
  const r = await post('/authorizations', body, key);
  expect(r.status).toBe(201);
  return r.body.authorization_id as string;
}

async function capture(authId: string, key = newKey()) {
  const r = await post(`/authorizations/${authId}/capture`, {}, key);
  expect(r.status).toBe(200);
  return r.body.capture_id as string;
}

describe('health and validation', () => {
  it('serves /healthz', async () => {
    const res = await app.inject({ method: 'GET', url: '/healthz' });
    expect(res.statusCode).toBe(200);
  });

  it('requires an Idempotency-Key on every non-admin POST', async () => {
    expect((await post('/authorizations', auth(), null)).status).toBe(400);
    const id = await authorize();
    expect((await post(`/authorizations/${id}/capture`, {}, null)).status).toBe(400);
    expect((await post(`/authorizations/${id}/void`, {}, null)).status).toBe(400);
    expect((await post(`/captures/whatever/refund`, {}, null)).status).toBe(400);
    expect(await ledger()).toHaveLength(1);
  });

  it('does not require a key on admin endpoints', async () => {
    expect((await post('/admin/faults', {}, null)).status).toBe(200);
    expect((await post('/admin/reset', undefined, null)).status).toBe(200);
  });

  it.each([
    [{ order_id: '', amount_minor: 100, currency: 'EUR' }],
    [{ order_id: 5, amount_minor: 100, currency: 'EUR' }],
    [{ order_id: 'o', amount_minor: 0, currency: 'EUR' }],
    [{ order_id: 'o', amount_minor: 1_000_000_001, currency: 'EUR' }],
    [{ order_id: 'o', amount_minor: 10.5, currency: 'EUR' }],
    [{ order_id: 'o', amount_minor: '100', currency: 'EUR' }],
    [{ order_id: 'o', amount_minor: 100, currency: 'eur' }],
    [{ order_id: 'o', amount_minor: 100, currency: 'EURO' }],
    [{ order_id: 'o', amount_minor: 100 }],
    [[1, 2]],
  ])('rejects invalid authorization body %j with 400', async (body) => {
    const r = await post('/authorizations', body);
    expect(r.status).toBe(400);
    expect(await ledger()).toHaveLength(0);
  });

  it('accepts the amount bounds', async () => {
    await authorize(auth('a', 1));
    await authorize(auth('b', 1_000_000_000));
  });

  it('accepts an empty JSON body on capture', async () => {
    const id = await authorize();
    const res = await app.inject({
      method: 'POST',
      url: `/authorizations/${id}/capture`,
      headers: { 'idempotency-key': newKey(), 'content-type': 'application/json' },
    });
    expect(res.statusCode).toBe(200);
  });

  it('ignores unknown fields', async () => {
    const r = await post('/authorizations', { ...auth(), extra: { nested: true } });
    expect(r.status).toBe(201);
  });
});

describe('state rules', () => {
  it('authorizes and captures the full amount', async () => {
    const id = await authorize(auth('o1', 2500, 'USD'));
    const r = await post(`/authorizations/${id}/capture`, {});
    expect(r.status).toBe(200);
    expect(r.body).toEqual({ capture_id: expect.any(String), status: 'captured', amount_minor: 2500 });
  });

  it('returns 404 for unknown authorizations and captures', async () => {
    expect((await post('/authorizations/nope/capture', {})).status).toBe(404);
    expect((await post('/authorizations/nope/void', {})).status).toBe(404);
    expect((await post('/captures/nope/refund', {})).status).toBe(404);
  });

  it('rejects a second capture under a different key with 409 already_captured', async () => {
    const id = await authorize();
    await capture(id);
    const r = await post(`/authorizations/${id}/capture`, {});
    expect(r).toEqual({ status: 409, body: { error: 'already_captured' } });
    expect((await ledger()).filter((e) => e.kind === 'capture')).toHaveLength(1);
  });

  it('rejects capture of a voided authorization with 409 voided', async () => {
    const id = await authorize();
    expect((await post(`/authorizations/${id}/void`, {})).status).toBe(200);
    const r = await post(`/authorizations/${id}/capture`, {});
    expect(r).toEqual({ status: 409, body: { error: 'voided' } });
  });

  it('rejects void of a captured authorization with 409 captured', async () => {
    const id = await authorize();
    await capture(id);
    expect(await post(`/authorizations/${id}/void`, {})).toEqual({ status: 409, body: { error: 'captured' } });
  });

  it('treats void of a voided authorization as idempotent without a new ledger entry', async () => {
    const id = await authorize();
    expect(await post(`/authorizations/${id}/void`, {})).toEqual({ status: 200, body: { status: 'voided' } });
    expect(await post(`/authorizations/${id}/void`, {})).toEqual({ status: 200, body: { status: 'voided' } });
    expect((await ledger()).filter((e) => e.kind === 'void')).toHaveLength(1);
  });

  it('refunds a capture once; a different key gets 409 already_refunded', async () => {
    const capId = await capture(await authorize());
    const r = await post(`/captures/${capId}/refund`, {});
    expect(r).toEqual({ status: 200, body: { refund_id: expect.any(String), status: 'refunded' } });
    expect(await post(`/captures/${capId}/refund`, {})).toEqual({ status: 409, body: { error: 'already_refunded' } });
    expect((await ledger()).filter((e) => e.kind === 'refund')).toHaveLength(1);
  });
});

describe('idempotency', () => {
  it('replays the original response for the same key and body without a new effect', async () => {
    const key = newKey();
    const first = await post('/authorizations', auth(), key);
    const second = await post('/authorizations', auth(), key);
    expect(first.status).toBe(201);
    expect(second).toEqual(first);
    expect(await ledger()).toHaveLength(1);
  });

  it('compares bodies independently of key order', async () => {
    const key = newKey();
    const first = await post('/authorizations', { order_id: 'x', amount_minor: 5, currency: 'EUR' }, key);
    const second = await post('/authorizations', { currency: 'EUR', amount_minor: 5, order_id: 'x' }, key);
    expect(second).toEqual(first);
  });

  it('returns 409 idempotency_key_reuse for the same key with a different body', async () => {
    const key = newKey();
    await post('/authorizations', auth('o', 100), key);
    const r = await post('/authorizations', auth('o', 200), key);
    expect(r).toEqual({ status: 409, body: { error: 'idempotency_key_reuse' } });
    expect(await ledger()).toHaveLength(1);
  });

  it('replays a capture with the same key', async () => {
    const id = await authorize();
    const key = newKey();
    const first = await post(`/authorizations/${id}/capture`, {}, key);
    const second = await post(`/authorizations/${id}/capture`, {}, key);
    expect(first.status).toBe(200);
    expect(second).toEqual(first);
    expect((await ledger()).filter((e) => e.kind === 'capture')).toHaveLength(1);
  });

  it('scopes keys per route path, so one key can be used for different operations', async () => {
    const key = 'shared-key';
    const id = await authorize(auth(), key);
    const r = await post(`/authorizations/${id}/capture`, {}, key);
    expect(r.status).toBe(200);
    const r2 = await post(`/captures/${r.body.capture_id}/refund`, {}, key);
    expect(r2.status).toBe(200);
    expect((await ledger()).map((e) => e.kind)).toEqual(['authorize', 'capture', 'refund']);
  });

  it('replays stored error responses (402, 409, 404)', async () => {
    await setFaults({ decline_amounts: [666] });
    const key = newKey();
    expect((await post('/authorizations', auth('o', 666), key)).status).toBe(402);
    // Declines stay stable even after the decline list changes.
    await setFaults({});
    expect(await post('/authorizations', auth('o', 666), key)).toEqual({ status: 402, body: { status: 'declined' } });
  });

  it('serves concurrent duplicates with exactly one effect', async () => {
    const key = newKey();
    const results = await Promise.all(Array.from({ length: 10 }, () => post('/authorizations', auth(), key)));
    const ids = new Set(results.map((r) => r.body.authorization_id));
    expect(ids.size).toBe(1);
    expect(await ledger()).toHaveLength(1);
  });
});

describe('ledger', () => {
  it('records every effective operation in order with full fields', async () => {
    const authKey = newKey();
    const id = await authorize(auth('order-A', 1234, 'GBP'), authKey);
    const capKey = newKey();
    const capId = await capture(id, capKey);
    const refKey = newKey();
    const refund = await post(`/captures/${capId}/refund`, {}, refKey);
    const id2 = await authorize(auth('order-B', 50, 'GBP'));
    const voidKey = newKey();
    await post(`/authorizations/${id2}/void`, {}, voidKey);

    const entries = await ledger();
    expect(entries.map((e) => e.seq)).toEqual([1, 2, 3, 4, 5]);
    expect(entries[0]).toMatchObject({
      kind: 'authorize',
      order_id: 'order-A',
      amount_minor: 1234,
      currency: 'GBP',
      authorization_id: id,
      capture_id: null,
      refund_id: null,
      idempotency_key: authKey,
    });
    expect(entries[1]).toMatchObject({ kind: 'capture', authorization_id: id, capture_id: capId, refund_id: null, idempotency_key: capKey, amount_minor: 1234 });
    expect(entries[2]).toMatchObject({
      kind: 'refund',
      order_id: 'order-A',
      authorization_id: id,
      capture_id: capId,
      refund_id: refund.body.refund_id,
      idempotency_key: refKey,
    });
    expect(entries[3]).toMatchObject({ kind: 'authorize', order_id: 'order-B' });
    expect(entries[4]).toMatchObject({ kind: 'void', order_id: 'order-B', authorization_id: id2, capture_id: null, idempotency_key: voidKey });
    for (const e of entries) expect(new Date(e.at).toISOString()).toBe(e.at);
  });

  it('does not record declines', async () => {
    await setFaults({ decline_amounts: [4242] });
    const r = await post('/authorizations', auth('o', 4242));
    expect(r).toEqual({ status: 402, body: { status: 'declined' } });
    expect(await ledger()).toHaveLength(0);
    const stats = (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
    expect(stats.declines).toBe(1);
  });

  it('reset clears ledger, idempotency records, and faults', async () => {
    const key = newKey();
    await authorize(auth(), key);
    await setFaults({ decline_amounts: [1999], fail_before_rate: 0.5 });
    expect((await post('/admin/reset', undefined, null)).status).toBe(200);
    expect(await ledger()).toHaveLength(0);
    const faults = (await app.inject({ method: 'GET', url: '/admin/faults' })).json();
    expect(faults).toMatchObject({ fail_before_rate: 0, decline_amounts: [] });
    // Same key is a fresh request after reset; 1999 is no longer declined.
    expect((await post('/authorizations', auth(), key)).status).toBe(201);
    expect(await ledger()).toHaveLength(1);
  });

  it('reports counts per kind in /admin/stats', async () => {
    await capture(await authorize());
    await authorize();
    const stats = (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
    expect(stats.counts).toEqual({ authorize: 2, capture: 1, void: 0, refund: 0 });
    expect(stats.faults_injected).toEqual({ fail_before: 0, timeout_after_success: 0, latency: 0 });
  });
});

describe('faults', () => {
  it('rejects invalid fault configs', async () => {
    for (const bad of [{ fail_before_rate: 2 }, { seed: 1.5 }, { hang_ms: -1 }, { decline_amounts: ['x'] }, [1]]) {
      const res = await app.inject({ method: 'POST', url: '/admin/faults', payload: bad });
      expect(res.statusCode).toBe(400);
    }
  });

  it('fail_before returns 503 with no effect and no idempotency record', async () => {
    await setFaults({ seed: 1, fail_before_rate: 1 });
    const key = newKey();
    const r = await post('/authorizations', auth(), key);
    expect(r.status).toBe(503);
    expect(await ledger()).toHaveLength(0);
    await setFaults({});
    // Retrying the same key now performs the operation.
    expect((await post('/authorizations', auth(), key)).status).toBe(201);
    expect(await ledger()).toHaveLength(1);
    const stats = (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
    expect(stats.faults_injected.fail_before).toBe(1);
  });

  it('does not apply faults to admin endpoints', async () => {
    await setFaults({ fail_before_rate: 1, latency_ms_max: 0 });
    expect((await app.inject({ method: 'GET', url: '/admin/ledger' })).statusCode).toBe(200);
    expect((await app.inject({ method: 'GET', url: '/healthz' })).statusCode).toBe(200);
    expect((await app.inject({ method: 'GET', url: '/admin/stats' })).statusCode).toBe(200);
  });

  it('latency_ms_max delays requests by a bounded amount', async () => {
    await setFaults({ seed: 3, latency_ms_max: 60 });
    const started = Date.now();
    for (let i = 0; i < 5; i++) await authorize();
    const elapsed = Date.now() - started;
    expect(elapsed).toBeLessThan(5 * 60 + 200);
    const stats = (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
    expect(stats.faults_injected.latency).toBe(5);
  });

  it('timeout_after_success records the effect, holds the response, and replays immediately', async () => {
    await setFaults({ seed: 7, timeout_after_success_rate: 1, hang_ms: 3000 });
    await app.listen({ port: 0, host: '127.0.0.1' });
    const base = `http://127.0.0.1:${(app.server.address() as AddressInfo).port}`;
    const key = newKey();
    const req = () =>
      fetch(`${base}/authorizations`, {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'idempotency-key': key },
        body: JSON.stringify(auth('slow-order')),
        signal: AbortSignal.timeout(300),
      });

    await expect(req()).rejects.toThrow();
    const entries = await ledger();
    expect(entries).toHaveLength(1);
    expect(entries[0]).toMatchObject({ kind: 'authorize', order_id: 'slow-order', idempotency_key: key });

    const started = Date.now();
    const retry = await req();
    expect(Date.now() - started).toBeLessThan(300);
    expect(retry.status).toBe(201);
    expect((await retry.json()).authorization_id).toBe(entries[0].authorization_id);
    expect(await ledger()).toHaveLength(1);

    const stats = (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
    expect(stats.faults_injected.timeout_after_success).toBe(1);
    expect(stats.held_responses).toBe(1);
    // Reset releases held responses.
    await post('/admin/reset', undefined, null);
    const after = (await app.inject({ method: 'GET', url: '/admin/stats' })).json();
    expect(after.held_responses).toBe(0);
  });

  it('timeout_after_success does not hold failed operations', async () => {
    await setFaults({ timeout_after_success_rate: 1, hang_ms: 5000 });
    const started = Date.now();
    expect((await post('/authorizations/nope/capture', {})).status).toBe(404);
    expect(Date.now() - started).toBeLessThan(1000);
  });

  it('produces the same fault sequence for the same seed and request sequence', async () => {
    async function run(seed: number) {
      await post('/admin/reset', undefined, null);
      await setFaults({ seed, fail_before_rate: 0.5 });
      const statuses: number[] = [];
      for (let i = 0; i < 40; i++) statuses.push((await post('/authorizations', auth(`o${i}`))).status);
      return statuses;
    }
    const a = await run(11);
    const b = await run(11);
    const c = await run(23);
    expect(a).toEqual(b);
    expect(a).not.toEqual(c);
    expect(a).toContain(503);
    expect(a).toContain(201);
  });

  it('draws faults with mulberry32 from the configured seed', async () => {
    await setFaults({ seed: 99, fail_before_rate: 0.3 });
    const rand = mulberry32(99);
    const expected: number[] = [];
    for (let i = 0; i < 20; i++) {
      rand(); // latency draw
      const fail = rand() < 0.3;
      rand(); // timeout draw
      expected.push(fail ? 503 : 201);
    }
    const actual: number[] = [];
    for (let i = 0; i < 20; i++) actual.push((await post('/authorizations', auth(`o${i}`))).status);
    expect(actual).toEqual(expected);
  });

  it('declines configured amounts with 402', async () => {
    await setFaults({ decline_amounts: [13, 1999] });
    expect(await post('/authorizations', auth('o', 13))).toEqual({ status: 402, body: { status: 'declined' } });
    expect((await post('/authorizations', auth('o', 14))).status).toBe(201);
  });
});
