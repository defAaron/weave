import { buildApp, DEFAULT_SUBSCRIBERS, parseSubscribers } from './app.js';

const port = Number(process.env.PORT ?? 8091);
const host = process.env.HOST ?? '0.0.0.0';
const subscribers = parseSubscribers(process.env.SUBSCRIBERS ?? DEFAULT_SUBSCRIBERS);

const app = buildApp({ subscribers, logger: { level: process.env.LOG_LEVEL ?? 'info' } });

for (const signal of ['SIGTERM', 'SIGINT'] as const) {
  process.once(signal, () => {
    app.close().finally(() => process.exit(0));
  });
}

try {
  await app.listen({ port, host });
  app.log.info({ subscribers }, 'chaos-transport ready');
} catch (err) {
  app.log.error(err);
  process.exit(1);
}
