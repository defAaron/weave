// Configuration comes only from environment variables (CONTRACTS.md §1.1).

export interface Config {
  port: number;
  host: string;
  databaseUrl: string;
  eventDeliveryUrl: string;
  logLevel: string;
}

function readPort(value: string | undefined, fallback: number): number {
  if (value === undefined || value === '') return fallback;
  const port = Number(value);
  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    throw new Error(`invalid PORT: ${value}`);
  }
  return port;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  return {
    port: readPort(env.PORT, 8081),
    host: env.HOST || '0.0.0.0',
    databaseUrl: env.DATABASE_URL || 'postgres://postgres:postgres@localhost:5432/orders',
    eventDeliveryUrl: (env.EVENT_DELIVERY_URL || 'http://localhost:8084').replace(/\/+$/, ''),
    logLevel: env.LOG_LEVEL || 'info',
  };
}
