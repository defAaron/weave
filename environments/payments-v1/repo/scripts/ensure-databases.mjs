// Creates the given PostgreSQL databases if they do not exist (no psql needed).
// Connection settings come from the standard PGHOST/PGPORT/PGUSER/PGPASSWORD variables; the
// maintenance database is PGDATABASE (default "postgres").
// Usage: node scripts/ensure-databases.mjs [--reset] <name>...
//   --reset  drop and recreate the databases (all data is lost)

import pg from 'pg';

const args = process.argv.slice(2);
const reset = args.includes('--reset');
const names = args.filter((a) => a !== '--reset');
for (const name of names) {
  if (!/^[a-z_][a-z0-9_]*$/.test(name)) {
    console.error(`invalid database name: ${name}`);
    process.exit(2);
  }
}

const config = {
  host: process.env.PGHOST || 'localhost',
  port: Number(process.env.PGPORT || 5432),
  user: process.env.PGUSER || 'postgres',
  password: process.env.PGPASSWORD ?? 'postgres',
  database: process.env.PGDATABASE || 'postgres',
};

async function connect(deadlineMs) {
  for (;;) {
    const client = new pg.Client(config);
    try {
      await client.connect();
      return client;
    } catch (err) {
      await client.end().catch(() => undefined);
      if (Date.now() > deadlineMs) {
        console.error(
          `cannot reach PostgreSQL at ${config.host}:${config.port} as ${config.user}: ${err.message}`,
        );
        process.exit(1);
      }
      await new Promise((r) => setTimeout(r, 500));
    }
  }
}

const client = await connect(Date.now() + 30_000);
try {
  for (const name of names) {
    if (reset) {
      await client.query(`DROP DATABASE IF EXISTS ${name} WITH (FORCE)`);
    }
    const exists = await client.query('SELECT 1 FROM pg_database WHERE datname = $1', [name]);
    if (exists.rowCount === 0) {
      await client.query(`CREATE DATABASE ${name}`);
      console.log(`created database ${name}`);
    }
  }
} finally {
  await client.end();
}
