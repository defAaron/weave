// Input validation for the legacy API (CONTRACTS.md §2, §9.1). Pure functions.

export interface CreateOrderInput {
  customer_id: string;
  sku: string;
  quantity: number;
  amount_minor: number;
  currency: string;
}

export type Validation<T> = { ok: true; value: T } | { ok: false; error: string };

export const SKU_PATTERN = /^[A-Z0-9-]{1,32}$/;
export const CURRENCY_PATTERN = /^[A-Z]{3}$/;
export const MAX_CUSTOMER_ID_LENGTH = 256;
export const MAX_IDEMPOTENCY_KEY_LENGTH = 255;

function isIntegerInRange(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;
}

/** Validates a POST /v1/orders body. Unknown fields are ignored (REQ-GEN-6). No type coercion. */
export function validateCreateOrder(body: unknown): Validation<CreateOrderInput> {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    return { ok: false, error: 'body must be a JSON object' };
  }
  const b = body as Record<string, unknown>;
  if (
    typeof b.customer_id !== 'string' ||
    b.customer_id.length === 0 ||
    b.customer_id.length > MAX_CUSTOMER_ID_LENGTH
  ) {
    return {
      ok: false,
      error: `customer_id must be a non-empty string of at most ${MAX_CUSTOMER_ID_LENGTH} characters`,
    };
  }
  if (typeof b.sku !== 'string' || !SKU_PATTERN.test(b.sku)) {
    return { ok: false, error: 'sku must match ^[A-Z0-9-]{1,32}$' };
  }
  if (!isIntegerInRange(b.quantity, 1, 100)) {
    return { ok: false, error: 'quantity must be an integer between 1 and 100' };
  }
  if (!isIntegerInRange(b.amount_minor, 1, 1_000_000_000)) {
    return { ok: false, error: 'amount_minor must be an integer between 1 and 1000000000' };
  }
  if (typeof b.currency !== 'string' || !CURRENCY_PATTERN.test(b.currency)) {
    return { ok: false, error: 'currency must be three uppercase letters (ISO 4217)' };
  }
  return {
    ok: true,
    value: {
      customer_id: b.customer_id,
      sku: b.sku,
      quantity: b.quantity,
      amount_minor: b.amount_minor,
      currency: b.currency,
    },
  };
}

/** Validates the optional Idempotency-Key header. Absent → value null. */
export function validateIdempotencyKey(
  header: string | string[] | undefined,
): Validation<string | null> {
  if (header === undefined) return { ok: true, value: null };
  if (Array.isArray(header)) {
    return { ok: false, error: 'Idempotency-Key must be given at most once' };
  }
  if (header.length === 0 || header.length > MAX_IDEMPOTENCY_KEY_LENGTH) {
    return {
      ok: false,
      error: `Idempotency-Key must be 1 to ${MAX_IDEMPOTENCY_KEY_LENGTH} characters`,
    };
  }
  return { ok: true, value: header };
}

/** True when two create requests carry the same order (used for Idempotency-Key reuse). */
export function sameCreateRequest(a: CreateOrderInput, b: CreateOrderInput): boolean {
  return (
    a.customer_id === b.customer_id &&
    a.sku === b.sku &&
    a.quantity === b.quantity &&
    a.amount_minor === b.amount_minor &&
    a.currency === b.currency
  );
}
