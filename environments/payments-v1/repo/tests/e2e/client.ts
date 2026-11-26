// Small HTTP helpers for the visible smoke tests. Base URLs come from the environment and default
// to the local ports used by scripts/dev-up.sh.

import { randomUUID } from 'node:crypto';

export const URLS = {
  order: process.env.ORDER_URL ?? 'http://localhost:8081',
  payment: process.env.PAYMENT_URL ?? 'http://localhost:8082',
  inventory: process.env.INVENTORY_URL ?? 'http://localhost:8083',
  events: process.env.EVENTS_URL ?? 'http://localhost:8084',
  gateway: process.env.GATEWAY_URL ?? 'http://localhost:8090',
  transport: process.env.TRANSPORT_URL ?? 'http://localhost:8091',
};

export interface Response {
  status: number;
  body: any;
}

export async function api(base: string, method: string, path: string, body?: unknown): Promise<Response> {
  const res = await fetch(`${base}${path}`, {
    method,
    headers: body === undefined ? {} : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(10_000),
  });
  const text = await res.text();
  let parsed: unknown = text;
  try {
    parsed = text === '' ? null : JSON.parse(text);
  } catch {
    // keep the raw text
  }
  return { status: res.status, body: parsed };
}

/** Polls `fn` until `done` holds for its result, or fails after `timeoutMs`. */
export async function poll<T>(
  fn: () => Promise<T>,
  done: (value: T) => boolean,
  timeoutMs = 30_000,
  what = 'condition',
): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  let last: T | undefined;
  for (;;) {
    try {
      last = await fn();
      if (done(last)) return last;
    } catch {
      // service may be briefly unavailable; keep polling
    }
    if (Date.now() > deadline) {
      throw new Error(`timed out after ${timeoutMs} ms waiting for ${what}; last value: ${JSON.stringify(last)}`);
    }
    await new Promise((r) => setTimeout(r, 200));
  }
}

/** A fresh SKU per test, matching ^[A-Z0-9-]{1,32}$. */
export function freshSku(): string {
  return `E2E-${randomUUID().slice(0, 8).toUpperCase()}`;
}

export function freshCustomer(): string {
  return `customer-${randomUUID()}`;
}

/** A random amount in minor units, unlikely to collide with other tests. */
export function freshAmount(): number {
  return 100_000 + Math.floor(Math.random() * 900_000);
}

export async function setStock(sku: string, quantity: number): Promise<void> {
  const res = await api(URLS.inventory, 'POST', '/admin/stock', { sku, quantity });
  if (res.status !== 200) throw new Error(`POST /admin/stock → ${res.status} ${JSON.stringify(res.body)}`);
}

export async function getStock(sku: string): Promise<Response> {
  return api(URLS.inventory, 'GET', `/stock/${sku}`);
}

export async function placeOrder(order: {
  sku: string;
  quantity: number;
  amount_minor: number;
  currency?: string;
}): Promise<string> {
  const res = await api(URLS.order, 'POST', '/v1/orders', {
    customer_id: freshCustomer(),
    currency: 'EUR',
    ...order,
  });
  if (res.status !== 201) throw new Error(`POST /v1/orders → ${res.status} ${JSON.stringify(res.body)}`);
  return res.body.order_id as string;
}

export async function getOrder(orderId: string): Promise<Response> {
  return api(URLS.order, 'GET', `/v1/orders/${orderId}`);
}

/** Waits until the order's legacy status is terminal and returns the order body. */
export async function waitForTerminal(orderId: string, timeoutMs = 30_000): Promise<any> {
  const res = await poll(
    () => getOrder(orderId),
    (r) => r.status === 200 && (r.body.status === 'CONFIRMED' || r.body.status === 'CANCELLED'),
    timeoutMs,
    `order ${orderId} to reach CONFIRMED or CANCELLED`,
  );
  return res.body;
}
