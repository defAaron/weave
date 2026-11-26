// Configuration comes only from environment variables (CONTRACTS.md §1.1, REQ-GEN-1).

export interface Config {
  port: number;
  databaseUrl: string;
  eventDeliveryUrl: string;
  reservationTtlMs: number;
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
    port: readInt(env, 'PORT', 8083),
    databaseUrl: env.DATABASE_URL || 'postgres://postgres:postgres@localhost:5432/inventory',
    eventDeliveryUrl: (env.EVENT_DELIVERY_URL || 'http://localhost:8084').replace(/\/+$/, ''),
    reservationTtlMs: readInt(env, 'RESERVATION_TTL_MS', 30000),
  };
}
