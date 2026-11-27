import Fastify, {
  LogController,
  type FastifyBaseLogger,
  type FastifyInstance,
  type FastifyRequest,
  type FastifyServerOptions,
} from 'fastify';
import { mulberry32 } from './prng.js';

/**
 * chaos-transport: an unreliable network between event-delivery and subscribers (contracts §7).
 *
 * `POST /deliver/:subscriber` forwards the raw body to `POST {baseUrl}/events` and relays the
 * subscriber's status and body. Faults are decided per request from a seeded PRNG: each request
 * consumes exactly six draws at arrival (fault selection x3, forward delay, replay delay,
 * drop delay), whether or not a fault is enabled, so the fault sequence depends only on the seed
 * and the order in which requests arrive.
 *
 * Fault selection is exclusive and evaluated in this order:
 *   1. `drop_before` with probability drop_before_rate: not forwarded, 504 after <= 50 ms.
 *   2. otherwise `drop_ack` with probability drop_ack_rate: forwarded, response discarded, 504.
 *   3. otherwise `duplicate` with probability duplicate_rate: forwarded and relayed normally, and one
 *      replay of the same body is scheduled after a uniform delay in [0, replay_delay_ms_max].
 * Every forwarded request (cases 2, 3, and no fault) is first delayed uniformly in [0, delay_ms_max].
 */

export type Fault = 'none' | 'drop_before' | 'drop_ack' | 'duplicate';

export interface TransportFaults {
  seed: number;
  drop_before_rate: number;
  drop_ack_rate: number;
  duplicate_rate: number;
  delay_ms_max: number;
  replay_delay_ms_max: number;
}

export interface LogEntry {
  seq: number;
  subscriber: string;
  event_id: string | null;
  type: string | null;
  key: string | null;
  fault: Fault;
  replay: boolean;
  /** Status the subscriber returned, or null if the request never got a subscriber response. */
  status: number | null;
  /** Status the transport returned to its caller (null for replays, which have no caller). */
  response_status: number | null;
  /** `unreachable` or `timeout` when forwarding failed, else null. */
  error: 'unreachable' | 'timeout' | null;
  at: string;
}

export interface BuildAppOptions {
  /** Subscriber name to base URL, e.g. `{ "order-service": "http://order-service:8081" }`. */
  subscribers: Record<string, string>;
  /** Timeout for each forward to a subscriber. Default 5000 ms (contracts REQ-EVT-5). */
  forwardTimeoutMs?: number;
  /** Passed to Fastify. Defaults to `false` (silent) for tests. */
  logger?: boolean | FastifyServerOptions['logger'];
  /**
   * Observation only: subscriber name to a secret token sent as `x-chaos-transport-token` on every
   * request forwarded to that subscriber, so an environment-owned subscriber can count events that
   * did not traverse the transport. Subscribers without a token get no extra header.
   */
  subscriberTokens?: Record<string, string>;
}

export const TOKEN_HEADER = 'x-chaos-transport-token';

/** Parses `name=token,name=token` (SUBSCRIBER_TOKENS). Empty input or an empty token gives none. */
export function parseSubscriberTokens(spec: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of spec.split(',')) {
    const item = part.trim();
    if (item === '') continue;
    const eq = item.indexOf('=');
    if (eq <= 0) throw new Error('invalid SUBSCRIBER_TOKENS entry (expected name=token)');
    const token = item.slice(eq + 1).trim();
    if (token !== '') out[item.slice(0, eq).trim()] = token;
  }
  return out;
}

const DROP_BEFORE_MAX_DELAY_MS = 50;

export const DEFAULT_SUBSCRIBERS =
  'order-service=http://order-service:8081,payment-service=http://payment-service:8082,inventory-service=http://inventory-service:8083';

/** Parses `name=baseUrl,name=baseUrl`. Throws on malformed entries. */
export function parseSubscribers(spec: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of spec.split(',')) {
    const item = part.trim();
    if (item === '') continue;
    const eq = item.indexOf('=');
    if (eq <= 0 || eq === item.length - 1) throw new Error(`invalid SUBSCRIBERS entry: ${item}`);
    const name = item.slice(0, eq).trim();
    const url = item.slice(eq + 1).trim();
    new URL(url); // validates
    out[name] = url.replace(/\/+$/, '');
  }
  return out;
}

export function defaultFaults(): TransportFaults {
  return { seed: 0, drop_before_rate: 0, drop_ack_rate: 0, duplicate_rate: 0, delay_ms_max: 0, replay_delay_ms_max: 0 };
}

export function parseFaults(input: unknown): TransportFaults | string {
  if (input === undefined || input === null) return defaultFaults();
  if (typeof input !== 'object' || Array.isArray(input)) return 'body must be a JSON object';
  const o = input as Record<string, unknown>;
  const cfg = defaultFaults();
  if (o.seed !== undefined) {
    if (!Number.isInteger(o.seed)) return 'seed must be an integer';
    cfg.seed = o.seed as number;
  }
  for (const k of ['drop_before_rate', 'drop_ack_rate', 'duplicate_rate'] as const) {
    if (o[k] === undefined) continue;
    const v = o[k];
    if (typeof v !== 'number' || !Number.isFinite(v) || v < 0 || v > 1) return `${k} must be a number in [0, 1]`;
    cfg[k] = v;
  }
  for (const k of ['delay_ms_max', 'replay_delay_ms_max'] as const) {
    if (o[k] === undefined) continue;
    const v = o[k];
    if (!Number.isInteger(v) || (v as number) < 0) return `${k} must be a non-negative integer`;
    cfg[k] = v as number;
  }
  return cfg;
}

interface Draw {
  fault: Fault;
  delayMs: number;
  replayDelayMs: number;
  dropDelayMs: number;
}

type ForwardResult =
  | { kind: 'ok'; status: number; body: string; contentType: string | null }
  | { kind: 'unreachable' | 'timeout'; message: string };

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function uniformInt(u: number, max: number): number {
  return max > 0 ? Math.floor(u * (max + 1)) : 0;
}

function envelopeMeta(raw: string): { event_id: string | null; type: string | null; key: string | null } {
  const pick = (o: Record<string, unknown>, k: string) => (typeof o[k] === 'string' ? (o[k] as string) : null);
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const o = parsed as Record<string, unknown>;
      return { event_id: pick(o, 'event_id'), type: pick(o, 'type'), key: pick(o, 'key') };
    }
  } catch {
    // Not JSON: forwarded as-is, logged without envelope fields.
  }
  return { event_id: null, type: null, key: null };
}

export function buildApp(options: BuildAppOptions): FastifyInstance {
  const subscribers = { ...options.subscribers };
  const tokens = { ...(options.subscriberTokens ?? {}) };
  const forwardTimeoutMs = options.forwardTimeoutMs ?? 5000;
  const app = Fastify({
    logger: options.logger ?? false,
    logController: new LogController({ disableRequestLogging: true }),
  }) as unknown as FastifyInstance;
  const log: FastifyBaseLogger = app.log;

  // Keep bodies raw so they are forwarded byte-for-byte; admin handlers parse JSON themselves.
  app.removeAllContentTypeParsers();
  app.addContentTypeParser('*', { parseAs: 'string' }, (_req, body, done) => done(null, body));

  // ---- state ----
  let faults = defaultFaults();
  let rand = mulberry32(faults.seed);
  let epoch = 0;
  let entries: LogEntry[] = [];
  let inFlight = 0;
  const replayTimers = new Set<NodeJS.Timeout>();
  let stats = freshStats();

  function freshStats() {
    return {
      requests: 0,
      forwarded: 0,
      dropped_before: 0,
      dropped_ack: 0,
      duplicated: 0,
      replays_delivered: 0,
      errors: 0,
    };
  }

  function draw(): Draw {
    const u1 = rand();
    const u2 = rand();
    const u3 = rand();
    const u4 = rand();
    const u5 = rand();
    const u6 = rand();
    let fault: Fault = 'none';
    if (u1 < faults.drop_before_rate) fault = 'drop_before';
    else if (u2 < faults.drop_ack_rate) fault = 'drop_ack';
    else if (u3 < faults.duplicate_rate) fault = 'duplicate';
    return {
      fault,
      delayMs: uniformInt(u4, faults.delay_ms_max),
      replayDelayMs: uniformInt(u5, faults.replay_delay_ms_max),
      dropDelayMs: uniformInt(u6, DROP_BEFORE_MAX_DELAY_MS),
    };
  }

  function append(entry: Omit<LogEntry, 'seq' | 'at'>): void {
    entries.push({ seq: entries.length + 1, ...entry, at: new Date().toISOString() });
  }

  async function forward(subscriber: string, baseUrl: string, raw: string): Promise<ForwardResult> {
    const headers: Record<string, string> = { 'content-type': 'application/json' };
    if (Object.hasOwn(tokens, subscriber)) headers[TOKEN_HEADER] = tokens[subscriber];
    try {
      const res = await fetch(`${baseUrl}/events`, {
        method: 'POST',
        headers,
        body: raw,
        signal: AbortSignal.timeout(forwardTimeoutMs),
      });
      const body = await res.text();
      return { kind: 'ok', status: res.status, body, contentType: res.headers.get('content-type') };
    } catch (err) {
      const e = err as Error;
      if (e.name === 'TimeoutError' || e.name === 'AbortError') return { kind: 'timeout', message: e.message };
      const cause = (e as Error & { cause?: { code?: string; message?: string } }).cause;
      return { kind: 'unreachable', message: cause?.code ?? cause?.message ?? e.message };
    }
  }

  function scheduleReplay(subscriber: string, baseUrl: string, raw: string, delayMs: number): void {
    const myEpoch = epoch;
    const timer = setTimeout(async () => {
      replayTimers.delete(timer);
      inFlight++;
      try {
        const r = await forward(subscriber, baseUrl, raw);
        if (myEpoch !== epoch) return;
        if (r.kind === 'ok') stats.replays_delivered++;
        else stats.errors++;
        append({
          subscriber,
          ...envelopeMeta(raw),
          fault: 'none',
          replay: true,
          status: r.kind === 'ok' ? r.status : null,
          response_status: null,
          error: r.kind === 'ok' ? null : r.kind,
        });
        log.info({ subscriber, status: r.kind === 'ok' ? r.status : r.kind }, 'replay delivered');
      } finally {
        inFlight--;
      }
    }, delayMs);
    replayTimers.add(timer);
  }

  function cancelReplays(): void {
    for (const t of replayTimers) clearTimeout(t);
    replayTimers.clear();
  }

  function rawBody(req: FastifyRequest): string {
    const b = req.body;
    if (typeof b === 'string') return b;
    if (b === undefined || b === null) return '';
    return JSON.stringify(b);
  }

  function jsonBody(req: FastifyRequest): { ok: true; value: unknown } | { ok: false } {
    const raw = rawBody(req).trim();
    if (raw === '') return { ok: true, value: undefined };
    try {
      return { ok: true, value: JSON.parse(raw) };
    } catch {
      return { ok: false };
    }
  }

  // ---- delivery ----

  app.post<{ Params: { subscriber: string } }>('/deliver/:subscriber', async (req, reply) => {
    const subscriber = req.params.subscriber;
    const baseUrl = Object.hasOwn(subscribers, subscriber) ? subscribers[subscriber] : undefined;
    if (baseUrl === undefined) return reply.code(404).send({ error: 'unknown_subscriber', subscriber });

    const raw = rawBody(req);
    const meta = envelopeMeta(raw);
    const d = draw();
    const myEpoch = epoch;
    inFlight++;
    try {
      if (myEpoch === epoch) stats.requests++;
      if (d.fault === 'drop_before') {
        await sleep(d.dropDelayMs);
        if (myEpoch === epoch) {
          stats.dropped_before++;
          append({ subscriber, ...meta, fault: 'drop_before', replay: false, status: null, response_status: 504, error: null });
        }
        return reply.code(504).send({ error: 'transport_timeout' });
      }

      if (d.delayMs > 0) await sleep(d.delayMs);
      const r = await forward(subscriber, baseUrl, raw);
      const current = myEpoch === epoch;
      if (current) stats.forwarded++;
      if (d.fault === 'duplicate' && current) {
        stats.duplicated++;
        scheduleReplay(subscriber, baseUrl, raw, d.replayDelayMs);
      }

      if (r.kind !== 'ok') {
        const code = r.kind === 'timeout' ? 504 : 502;
        if (current) {
          stats.errors++;
          append({ subscriber, ...meta, fault: d.fault, replay: false, status: null, response_status: code, error: r.kind });
        }
        log.info({ subscriber, error: r.kind, detail: r.message }, 'subscriber not reachable');
        return reply.code(code).send({ error: r.kind === 'timeout' ? 'subscriber_timeout' : 'subscriber_unreachable' });
      }

      if (d.fault === 'drop_ack') {
        if (current) {
          stats.dropped_ack++;
          append({ subscriber, ...meta, fault: 'drop_ack', replay: false, status: r.status, response_status: 504, error: null });
        }
        return reply.code(504).send({ error: 'transport_timeout' });
      }

      if (current) {
        append({ subscriber, ...meta, fault: d.fault, replay: false, status: r.status, response_status: r.status, error: null });
      }
      reply.code(r.status);
      reply.header('content-type', r.contentType ?? 'application/json');
      return reply.send(r.body);
    } finally {
      inFlight--;
    }
  });

  // ---- admin ----

  app.get('/healthz', async () => ({ status: 'ok' }));

  app.get('/admin/faults', async () => faults);

  app.post('/admin/faults', async (req, reply) => {
    const body = jsonBody(req);
    if (!body.ok) return reply.code(400).send({ error: 'invalid_json' });
    const parsed = parseFaults(body.value);
    if (typeof parsed === 'string') return reply.code(400).send({ error: 'invalid_faults', detail: parsed });
    faults = parsed;
    rand = mulberry32(faults.seed);
    log.info({ faults }, 'faults configured');
    return faults;
  });

  app.get('/admin/stats', async () => ({
    in_flight: inFlight,
    scheduled_replays: replayTimers.size,
    ...stats,
  }));

  app.get<{ Querystring: { since?: string } }>('/admin/log', async (req) => {
    const since = Number(req.query.since ?? 0);
    return { entries: Number.isFinite(since) && since > 0 ? entries.filter((e) => e.seq > since) : entries };
  });

  app.get('/admin/subscribers', async () => ({ subscribers }));

  app.post('/admin/reset', async () => {
    epoch++;
    cancelReplays();
    faults = defaultFaults();
    rand = mulberry32(faults.seed);
    entries = [];
    stats = freshStats();
    return { status: 'reset' };
  });

  app.addHook('onClose', async () => {
    cancelReplays();
  });

  return app;
}
