import { randomUUID } from 'node:crypto';
import Fastify, {
  LogController,
  type FastifyBaseLogger,
  type FastifyInstance,
  type FastifyReply,
  type FastifyRequest,
  type FastifyServerOptions,
} from 'fastify';
import { mulberry32 } from './prng.js';

/**
 * fake-gateway: an in-memory external payment gateway (contracts §8).
 *
 * Its ledger records every operation that took effect and is the grader's ground truth for money
 * movement. All state lives in memory and is cleared by `POST /admin/reset`.
 *
 * Idempotency: every non-admin POST needs an `Idempotency-Key`. Records are scoped per
 * (method, request path including ids, key). Operations run synchronously after the fault and
 * latency stage, so the record for a request is stored atomically with its effect: there is no
 * "in progress" window in which a duplicate could observe a half-finished request. A duplicate that
 * arrives while the original response is being held back by `timeout_after_success` sees the
 * stored record and is answered immediately.
 *
 * Fault decisions: every non-admin POST that carries an `Idempotency-Key` consumes exactly three
 * PRNG draws at arrival (latency, fail_before, timeout_after_success), whether or not the
 * corresponding fault is enabled, so the fault sequence depends only on the seed and the order of
 * requests.
 */

export type LedgerKind = 'authorize' | 'capture' | 'void' | 'refund';

export interface LedgerEntry {
  seq: number;
  kind: LedgerKind;
  order_id: string;
  amount_minor: number;
  currency: string;
  authorization_id: string;
  capture_id: string | null;
  refund_id: string | null;
  idempotency_key: string;
  at: string;
}

export interface FaultConfig {
  seed: number;
  fail_before_rate: number;
  timeout_after_success_rate: number;
  hang_ms: number;
  latency_ms_max: number;
  decline_amounts: number[];
}

export interface BuildAppOptions {
  /** Passed to Fastify. Defaults to `false` (silent) for tests. */
  logger?: boolean | FastifyServerOptions['logger'];
}

interface Authorization {
  id: string;
  order_id: string;
  amount_minor: number;
  currency: string;
  status: 'authorized' | 'captured' | 'voided';
  capture_id: string | null;
}

interface Capture {
  id: string;
  authorization_id: string;
  order_id: string;
  amount_minor: number;
  currency: string;
  refund_id: string | null;
}

interface Result {
  status: number;
  body: unknown;
}

interface IdempotencyRecord {
  fingerprint: string;
  result: Result;
}

interface Draw {
  latencyMs: number;
  failBefore: boolean;
  timeoutAfterSuccess: boolean;
}

const DEFAULT_HANG_MS = 10_000;
const CURRENCY_RE = /^[A-Z]{3}$/;
const MAX_AMOUNT = 1_000_000_000;

export function defaultFaults(): FaultConfig {
  return {
    seed: 0,
    fail_before_rate: 0,
    timeout_after_success_rate: 0,
    hang_ms: DEFAULT_HANG_MS,
    latency_ms_max: 0,
    decline_amounts: [],
  };
}

/** Parses and validates a `POST /admin/faults` body. Returns an error message on invalid input. */
export function parseFaults(input: unknown): FaultConfig | string {
  if (input === undefined || input === null) return defaultFaults();
  if (typeof input !== 'object' || Array.isArray(input)) return 'body must be a JSON object';
  const o = input as Record<string, unknown>;
  const cfg = defaultFaults();
  if (o.seed !== undefined) {
    if (!Number.isInteger(o.seed)) return 'seed must be an integer';
    cfg.seed = o.seed as number;
  }
  for (const k of ['fail_before_rate', 'timeout_after_success_rate'] as const) {
    if (o[k] === undefined) continue;
    const v = o[k];
    if (typeof v !== 'number' || !Number.isFinite(v) || v < 0 || v > 1) return `${k} must be a number in [0, 1]`;
    cfg[k] = v;
  }
  for (const k of ['hang_ms', 'latency_ms_max'] as const) {
    if (o[k] === undefined) continue;
    const v = o[k];
    if (!Number.isInteger(v) || (v as number) < 0) return `${k} must be a non-negative integer`;
    cfg[k] = v as number;
  }
  if (o.decline_amounts !== undefined) {
    const v = o.decline_amounts;
    if (!Array.isArray(v) || !v.every((x) => Number.isInteger(x))) return 'decline_amounts must be an array of integers';
    cfg.decline_amounts = [...(v as number[])];
  }
  return cfg;
}

/** Deterministic JSON serialization with sorted object keys, used to compare request bodies. */
function canonical(value: unknown): string {
  if (value === undefined) return '{}';
  return JSON.stringify(sortKeys(value));
}

function sortKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortKeys);
  if (value !== null && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const k of Object.keys(value as object).sort()) out[k] = sortKeys((value as Record<string, unknown>)[k]);
    return out;
  }
  return value;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function buildApp(options: BuildAppOptions = {}): FastifyInstance {
  const app = Fastify({
    logger: options.logger ?? false,
    logController: new LogController({ disableRequestLogging: true }),
  }) as unknown as FastifyInstance;
  const log: FastifyBaseLogger = app.log;

  // Accept an empty body with `content-type: application/json` (common for capture/void/refund).
  app.removeContentTypeParser('application/json');
  app.addContentTypeParser('application/json', { parseAs: 'string' }, (_req, body, done) => {
    const text = (body as string).trim();
    if (text === '') return done(null, undefined);
    try {
      done(null, JSON.parse(text));
    } catch {
      const err = new Error('invalid JSON body') as Error & { statusCode: number };
      err.statusCode = 400;
      done(err, undefined);
    }
  });

  // ---- state ----
  let authorizations = new Map<string, Authorization>();
  let captures = new Map<string, Capture>();
  let ledger: LedgerEntry[] = [];
  let idempotency = new Map<string, IdempotencyRecord>();
  let faults = defaultFaults();
  let rand = mulberry32(faults.seed);
  const hangs = new Set<{ timer: NodeJS.Timeout; release: () => void }>();
  let stats = freshStats();

  function freshStats() {
    return {
      requests: 0,
      replays: 0,
      key_reuse_conflicts: 0,
      declines: 0,
      faults_injected: { fail_before: 0, timeout_after_success: 0, latency: 0 },
    };
  }

  function releaseHangs(): void {
    for (const h of hangs) {
      clearTimeout(h.timer);
      h.release();
    }
    hangs.clear();
  }

  function hang(ms: number): Promise<void> {
    return new Promise((resolve) => {
      const h = {
        timer: setTimeout(() => {
          hangs.delete(h);
          resolve();
        }, ms),
        release: resolve,
      };
      hangs.add(h);
    });
  }

  function draw(): Draw {
    const u1 = rand();
    const u2 = rand();
    const u3 = rand();
    return {
      latencyMs: faults.latency_ms_max > 0 ? Math.floor(u1 * (faults.latency_ms_max + 1)) : 0,
      failBefore: u2 < faults.fail_before_rate,
      timeoutAfterSuccess: u3 < faults.timeout_after_success_rate,
    };
  }

  function record(entry: Omit<LedgerEntry, 'seq' | 'at'>): void {
    ledger.push({ seq: ledger.length + 1, ...entry, at: new Date().toISOString() });
  }

  type Operation = (req: FastifyRequest, key: string) => Result;

  /**
   * Common pipeline for every non-admin POST: key check, fault draw, latency, fail_before,
   * idempotency lookup, the operation itself, and the timeout_after_success hold.
   */
  async function handle(req: FastifyRequest, reply: FastifyReply, op: Operation): Promise<FastifyReply> {
    const rawKey = req.headers['idempotency-key'];
    const key = Array.isArray(rawKey) ? rawKey[0] : rawKey;
    if (typeof key !== 'string' || key.trim() === '') {
      return reply.code(400).send({ error: 'missing_idempotency_key' });
    }
    stats.requests++;
    const d = draw();
    if (d.latencyMs > 0) {
      stats.faults_injected.latency++;
      await sleep(d.latencyMs);
    }
    if (d.failBefore) {
      stats.faults_injected.fail_before++;
      log.info({ path: req.url, key }, 'fault: fail_before');
      return reply.code(503).send({ error: 'service_unavailable' });
    }

    const path = req.url.split('?')[0];
    const scope = `${req.method} ${path}\n${key}`;
    const fingerprint = canonical(req.body);
    const existing = idempotency.get(scope);
    if (existing) {
      if (existing.fingerprint !== fingerprint) {
        stats.key_reuse_conflicts++;
        return reply.code(409).send({ error: 'idempotency_key_reuse' });
      }
      stats.replays++;
      return reply.code(existing.result.status).send(existing.result.body);
    }

    const ledgerBefore = ledger.length;
    const result = op(req, key);
    idempotency.set(scope, { fingerprint, result });

    const tookEffect = ledger.length > ledgerBefore;
    if (tookEffect && result.status >= 200 && result.status < 300 && d.timeoutAfterSuccess) {
      stats.faults_injected.timeout_after_success++;
      log.info({ path, key, hang_ms: faults.hang_ms }, 'fault: timeout_after_success');
      await hang(faults.hang_ms);
    }
    return reply.code(result.status).send(result.body);
  }

  function bodyObject(req: FastifyRequest): Record<string, unknown> | null {
    const b = req.body;
    if (b === null || typeof b !== 'object' || Array.isArray(b)) return null;
    return b as Record<string, unknown>;
  }

  // ---- gateway API ----

  app.post('/authorizations', (req, reply) =>
    handle(req, reply, (r, key) => {
      const b = bodyObject(r);
      if (!b) return { status: 400, body: { error: 'invalid_request', detail: 'body must be a JSON object' } };
      const { order_id, amount_minor, currency } = b;
      if (typeof order_id !== 'string' || order_id === '') {
        return { status: 400, body: { error: 'invalid_request', detail: 'order_id must be a non-empty string' } };
      }
      if (!Number.isInteger(amount_minor) || (amount_minor as number) < 1 || (amount_minor as number) > MAX_AMOUNT) {
        return { status: 400, body: { error: 'invalid_request', detail: 'amount_minor must be an integer in 1..1000000000' } };
      }
      if (typeof currency !== 'string' || !CURRENCY_RE.test(currency)) {
        return { status: 400, body: { error: 'invalid_request', detail: 'currency must match ^[A-Z]{3}$' } };
      }
      if (faults.decline_amounts.includes(amount_minor as number)) {
        stats.declines++;
        return { status: 402, body: { status: 'declined' } };
      }
      const auth: Authorization = {
        id: randomUUID(),
        order_id,
        amount_minor: amount_minor as number,
        currency,
        status: 'authorized',
        capture_id: null,
      };
      authorizations.set(auth.id, auth);
      record({
        kind: 'authorize',
        order_id,
        amount_minor: auth.amount_minor,
        currency,
        authorization_id: auth.id,
        capture_id: null,
        refund_id: null,
        idempotency_key: key,
      });
      return { status: 201, body: { authorization_id: auth.id, status: 'authorized' } };
    }),
  );

  app.post<{ Params: { id: string } }>('/authorizations/:id/capture', (req, reply) =>
    handle(req, reply, (_r, key) => {
      const auth = authorizations.get(req.params.id);
      if (!auth) return { status: 404, body: { error: 'authorization_not_found' } };
      if (auth.status === 'voided') return { status: 409, body: { error: 'voided' } };
      if (auth.status === 'captured') return { status: 409, body: { error: 'already_captured' } };
      const cap: Capture = {
        id: randomUUID(),
        authorization_id: auth.id,
        order_id: auth.order_id,
        amount_minor: auth.amount_minor,
        currency: auth.currency,
        refund_id: null,
      };
      captures.set(cap.id, cap);
      auth.status = 'captured';
      auth.capture_id = cap.id;
      record({
        kind: 'capture',
        order_id: auth.order_id,
        amount_minor: auth.amount_minor,
        currency: auth.currency,
        authorization_id: auth.id,
        capture_id: cap.id,
        refund_id: null,
        idempotency_key: key,
      });
      return { status: 200, body: { capture_id: cap.id, status: 'captured', amount_minor: cap.amount_minor } };
    }),
  );

  app.post<{ Params: { id: string } }>('/authorizations/:id/void', (req, reply) =>
    handle(req, reply, (_r, key) => {
      const auth = authorizations.get(req.params.id);
      if (!auth) return { status: 404, body: { error: 'authorization_not_found' } };
      if (auth.status === 'captured') return { status: 409, body: { error: 'captured' } };
      if (auth.status === 'voided') return { status: 200, body: { status: 'voided' } };
      auth.status = 'voided';
      record({
        kind: 'void',
        order_id: auth.order_id,
        amount_minor: auth.amount_minor,
        currency: auth.currency,
        authorization_id: auth.id,
        capture_id: null,
        refund_id: null,
        idempotency_key: key,
      });
      return { status: 200, body: { status: 'voided' } };
    }),
  );

  app.post<{ Params: { id: string } }>('/captures/:id/refund', (req, reply) =>
    handle(req, reply, (_r, key) => {
      const cap = captures.get(req.params.id);
      if (!cap) return { status: 404, body: { error: 'capture_not_found' } };
      if (cap.refund_id !== null) return { status: 409, body: { error: 'already_refunded' } };
      cap.refund_id = randomUUID();
      record({
        kind: 'refund',
        order_id: cap.order_id,
        amount_minor: cap.amount_minor,
        currency: cap.currency,
        authorization_id: cap.authorization_id,
        capture_id: cap.id,
        refund_id: cap.refund_id,
        idempotency_key: key,
      });
      return { status: 200, body: { refund_id: cap.refund_id, status: 'refunded' } };
    }),
  );

  // ---- admin API (no idempotency key, no faults) ----

  app.get('/healthz', async () => ({ status: 'ok' }));

  app.get('/admin/ledger', async () => ({ entries: ledger }));

  app.get('/admin/faults', async () => faults);

  app.post('/admin/faults', async (req, reply) => {
    const parsed = parseFaults(req.body);
    if (typeof parsed === 'string') return reply.code(400).send({ error: 'invalid_faults', detail: parsed });
    faults = parsed;
    rand = mulberry32(faults.seed);
    log.info({ faults }, 'faults configured');
    return faults;
  });

  app.post('/admin/reset', async () => {
    releaseHangs();
    authorizations = new Map();
    captures = new Map();
    ledger = [];
    idempotency = new Map();
    faults = defaultFaults();
    rand = mulberry32(faults.seed);
    stats = freshStats();
    return { status: 'reset' };
  });

  app.get('/admin/stats', async () => {
    const counts: Record<LedgerKind, number> = { authorize: 0, capture: 0, void: 0, refund: 0 };
    for (const e of ledger) counts[e.kind]++;
    return {
      counts,
      ledger_entries: ledger.length,
      requests: stats.requests,
      replays: stats.replays,
      key_reuse_conflicts: stats.key_reuse_conflicts,
      declines: stats.declines,
      faults_injected: { ...stats.faults_injected },
      held_responses: hangs.size,
    };
  });

  app.addHook('onClose', async () => {
    releaseHangs();
  });

  return app;
}
