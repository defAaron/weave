import { buildApp, DEFAULT_SUBSCRIBERS, parseSubscriberTokens, parseSubscribers } from './app.js';

const port = Number(process.env.PORT ?? 8091);
const host = process.env.HOST ?? '0.0.0.0';
const subscribers = parseSubscribers(process.env.SUBSCRIBERS ?? DEFAULT_SUBSCRIBERS);

// Observation only (grader): per-subscriber tokens marking requests that traversed the transport.
const subscriberTokens = parseSubscriberTokens(process.env.SUBSCRIBER_TOKENS ?? '');

const app = buildApp({ subscribers, subscriberTokens, logger: { level: process.env.LOG_LEVEL ?? 'info' } });

for (const signal of ['SIGTERM', 'SIGINT'] as const) {
  process.once(signal, () => {
    app.close().finally(() => process.exit(0));
  });
}

try {
  await app.listen({ port, host });
  app.log.info({ subscribers, tokens: Object.keys(subscriberTokens) }, 'chaos-transport ready');
} catch (err) {
  app.log.error(err);
  process.exit(1);
}
