// Configuration comes only from environment variables (CONTRACTS.md §1.1, REQ-GEN-1).

export interface Config {
  port: number;
  databaseUrl: string;
  transportUrl: string;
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
    port: readInt(env, 'PORT', 8084),
    databaseUrl: env.DATABASE_URL || 'postgres://postgres:postgres@localhost:5432/events',
    transportUrl: (env.TRANSPORT_URL || 'http://localhost:8091').replace(/\/+$/, ''),
  };
}
