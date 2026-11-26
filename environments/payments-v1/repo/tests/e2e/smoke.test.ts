// Visible smoke tests: development feedback only. They cover a few no-fault flows end to end and
// are far from complete; the hidden grader checks every MUST in CONTRACTS.md, including faults,
// restarts, and concurrency.

import { describe, expect, it } from 'vitest';
import {
  URLS,
  api,
  freshAmount,
  freshSku,
  getOrder,
  getStock,
  placeOrder,
  poll,
  setStock,
  waitForTerminal,
} from './client.js';

const LEGACY_ORDER_FIELDS = [
  'amount_minor',
  'cancel_reason',
  'created_at',
  'currency',
  'customer_id',
  'order_id',
  'quantity',
  'sku',
  'status',
  'updated_at',
];

async function waitForStock(sku: string, expected: { available: number; reserved: number; sold: number }) {
  const res = await poll(
    () => getStock(sku),
    (r) =>
      r.status === 200 &&
      r.body.available === expected.available &&
      r.body.reserved === expected.reserved &&
      r.body.sold === expected.sold,
    30_000,
    `stock of ${sku} to be ${JSON.stringify(expected)}`,
  );
  return res.body;
}

describe('payments-v1 smoke', () => {
  it('all services are healthy', async () => {
    for (const [name, base] of Object.entries(URLS)) {
      const res = await api(base, 'GET', '/healthz');
      expect(res.status, `${name} /healthz`).toBe(200);
    }
  });

  it('happy path: an order with stock and payment is CONFIRMED and the unit is sold', async () => {
    const sku = freshSku();
    await setStock(sku, 3);
    expect((await getStock(sku)).body).toEqual({ sku, available: 3, reserved: 0, sold: 0 });

    const amount = freshAmount();
    const orderId = await placeOrder({ sku, quantity: 1, amount_minor: amount });
    const placed = await getOrder(orderId);
    expect(placed.status).toBe(200);
    expect(Object.keys(placed.body).sort()).toEqual(LEGACY_ORDER_FIELDS);

    const order = await waitForTerminal(orderId);
    expect(order).toMatchObject({ order_id: orderId, status: 'CONFIRMED', cancel_reason: null, sku, quantity: 1, amount_minor: amount });

    expect(await waitForStock(sku, { available: 2, reserved: 0, sold: 1 })).toEqual({
      sku,
      available: 2,
      reserved: 0,
      sold: 1,
    });

    const payment = await api(URLS.payment, 'GET', `/payments/${orderId}`);
    expect(payment.status).toBe(200);
    expect(payment.body).toMatchObject({ order_id: orderId, status: 'captured', amount_minor: amount, currency: 'EUR' });
    expect(typeof payment.body.payment_id).toBe('string');
  });

  it('insufficient stock: the order is CANCELLED with stock_rejected', async () => {
    const sku = freshSku();
    await setStock(sku, 1);
    const orderId = await placeOrder({ sku, quantity: 2, amount_minor: freshAmount() });

    const order = await waitForTerminal(orderId);
    expect(order).toMatchObject({ status: 'CANCELLED', cancel_reason: 'stock_rejected' });
    expect(await waitForStock(sku, { available: 1, reserved: 0, sold: 0 })).toBeTruthy();
  });

  it('declined payment: the order is CANCELLED with payment_failed and the stock is released', async () => {
    const sku = freshSku();
    await setStock(sku, 2);
    const amount = freshAmount();
    const faults = await api(URLS.gateway, 'POST', '/admin/faults', { decline_amounts: [amount] });
    expect(faults.status).toBeLessThan(300);
    try {
      const orderId = await placeOrder({ sku, quantity: 2, amount_minor: amount });
      const order = await waitForTerminal(orderId);
      expect(order).toMatchObject({ status: 'CANCELLED', cancel_reason: 'payment_failed' });
      expect(await waitForStock(sku, { available: 2, reserved: 0, sold: 0 })).toBeTruthy();

      const payment = await poll(
        () => api(URLS.payment, 'GET', `/payments/${orderId}`),
        (r) => r.status === 200 && r.body.status === 'failed',
        30_000,
        `payment of ${orderId} to be failed`,
      );
      expect(payment.body.payment_id).toBeNull();
    } finally {
      await api(URLS.gateway, 'POST', '/admin/faults', { decline_amounts: [] });
    }
  });

  it('customer cancel: the order is CANCELLED with customer_cancelled and nothing is kept', async () => {
    const sku = freshSku();
    await setStock(sku, 5);
    const orderId = await placeOrder({ sku, quantity: 2, amount_minor: freshAmount() });

    // Cancelling right after placing almost always wins the race against the saga. If the saga
    // got past payment first, cancellation is correctly refused and the order completes instead.
    const cancel = await api(URLS.order, 'POST', `/v1/orders/${orderId}/cancel`);
    expect([200, 409]).toContain(cancel.status);
    const order = await waitForTerminal(orderId);

    if (cancel.status === 200) {
      expect(cancel.body).toEqual({ order_id: orderId, status: 'CANCELLED' });
      expect(order).toMatchObject({ status: 'CANCELLED', cancel_reason: 'customer_cancelled' });
      expect(await waitForStock(sku, { available: 5, reserved: 0, sold: 0 })).toBeTruthy();
      // payment-service may never have seen the order (404); if it did, nothing stays charged.
      const payment = await poll(
        () => api(URLS.payment, 'GET', `/payments/${orderId}`),
        (r) => r.status === 404 || (r.status === 200 && r.body.status !== 'pending'),
        30_000,
        `payment of ${orderId} to settle`,
      );
      if (payment.status === 200) expect(payment.body.status).not.toBe('captured');
      // A cancelled order cannot be cancelled again.
      expect((await api(URLS.order, 'POST', `/v1/orders/${orderId}/cancel`)).status).toBe(409);
    } else {
      expect(cancel.body).toEqual({ error: 'not_cancellable' });
      expect(order.status).toBe('CONFIRMED');
    }
  });
});
