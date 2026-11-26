// Configuration comes only from environment variables (CONTRACTS.md §1.1, REQ-GEN-1).

export interface Config {
  port: number;
  databaseUrl: string;
  eventDeliveryUrl: string;
  gatewayUrl: string;
  gatewayTimeoutMs: number;
  paymentDeadlineMs: number;
}

function readInt(env: NodeJS.ProcessEnv, name: string, fallback: number): number {
  const raw = env[name];
  if (raw === undefined || raw === '') return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 0) throw new Error(`invalid ${name}: ${raw}`);
  return value;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  return {
    port: readInt(env, 'PORT', 8082),
    databaseUrl: env.DATABASE_URL || 'postgres://postgres:postgres@localhost:5432/payments',
    eventDeliveryUrl: (env.EVENT_DELIVERY_URL || 'http://localhost:8084').replace(/\/+$/, ''),
    gatewayUrl: (env.GATEWAY_URL || 'http://localhost:8090').replace(/\/+$/, ''),
    gatewayTimeoutMs: readInt(env, 'GATEWAY_TIMEOUT_MS', 2000),
    paymentDeadlineMs: readInt(env, 'PAYMENT_DEADLINE_MS', 20000),
  };
}
