// fake-gateway client (§8). Classifies every response as definitive or uncertain (REQ-PAY-2).

export type GatewayResult =
  | { kind: 'ok'; status: number; body: Record<string, unknown> }
  | { kind: 'declined' } // 402
  | { kind: 'conflict'; body: unknown } // 409
  | { kind: 'rejected'; status: number; body: unknown } // other 4xx: definitive, not retried
  | { kind: 'uncertain'; timedOut: boolean; detail: string }; // timeout, network error, 5xx

export class GatewayClient {
  constructor(
    private readonly baseUrl: string,
    private readonly timeoutMs: number,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {}

  async post(path: string, idempotencyKey: string, body: Record<string, unknown>): Promise<GatewayResult> {
    let res: Response;
    let text: string;
    try {
      res = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'idempotency-key': idempotencyKey },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
      text = await res.text();
    } catch (err) {
      const e = err as Error;
      const timedOut = e.name === 'TimeoutError' || e.name === 'AbortError';
      return { kind: 'uncertain', timedOut, detail: `${e.name}: ${e.message}` };
    }
    let parsed: unknown = null;
    try {
      parsed = text === '' ? null : JSON.parse(text);
    } catch {
      parsed = text;
    }
    return classify(res.status, parsed);
  }

  authorize(orderId: string, key: string, amountMinor: number, currency: string): Promise<GatewayResult> {
    return this.post('/authorizations', key, { order_id: orderId, amount_minor: amountMinor, currency });
  }

  capture(authorizationId: string, key: string): Promise<GatewayResult> {
    return this.post(`/authorizations/${encodeURIComponent(authorizationId)}/capture`, key, {});
  }

  void(authorizationId: string, key: string): Promise<GatewayResult> {
    return this.post(`/authorizations/${encodeURIComponent(authorizationId)}/void`, key, {});
  }

  refund(captureId: string, key: string): Promise<GatewayResult> {
    return this.post(`/captures/${encodeURIComponent(captureId)}/refund`, key, {});
  }
}

export function classify(status: number, body: unknown): GatewayResult {
  if (status >= 200 && status < 300) {
    const obj = typeof body === 'object' && body !== null ? (body as Record<string, unknown>) : {};
    return { kind: 'ok', status, body: obj };
  }
  if (status === 402) return { kind: 'declined' };
  if (status === 409) return { kind: 'conflict', body };
  if (status === 408 || status === 429 || status >= 500) {
    return { kind: 'uncertain', timedOut: false, detail: `HTTP ${status}` };
  }
  return { kind: 'rejected', status, body };
}
