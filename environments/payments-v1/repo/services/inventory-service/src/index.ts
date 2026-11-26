// inventory-service entry point. Owned by the inventory role; see README.md for what to implement.

import Fastify from 'fastify';
import pg from 'pg';
import { loadConfig } from './config.js';

const config = loadConfig();
const app = Fastify({ logger: true });

const pool = new pg.Pool({ connectionString: config.databaseUrl });
pool.on('error', (err) => app.log.warn({ err }, 'idle database client error'));

// TODO(REQ-GEN-2): create this service's schema at startup if it does not exist.

app.get('/healthz', async (_req, reply) => {
  // TODO(REQ-GEN-3): report healthy only once the schema is ready as well.
  try {
    await pool.query('SELECT 1');
  } catch {
    return reply.code(503).send({ status: 'database_unreachable' });
  }
  return { status: 'ok' };
});

// TODO: implement the endpoints and behavior listed in README.md.

await app.listen({ port: config.port, host: '0.0.0.0' });

async function shutdown() {
  await app.close();
  await pool.end();
  process.exit(0);
}
process.on('SIGTERM', () => void shutdown());
process.on('SIGINT', () => void shutdown());
