// Shared Fastify setup: JSON bodies regardless of content-type, quiet request logging, and a JSON
// error handler.

import Fastify, { LogController, type FastifyInstance } from 'fastify';

class BadRequest extends Error {
  readonly statusCode = 400;
}

function parseJsonBody(body: string): unknown {
  if (body.trim() === '') return undefined;
  try {
    return JSON.parse(body);
  } catch {
    throw new BadRequest('body is not valid JSON');
  }
}

export function createHttpApp(logLevel: string | false): FastifyInstance {
  const app = Fastify({
    logger: logLevel === false ? false : { level: logLevel },
    logController: new LogController({ disableRequestLogging: true }),
  });
  app.removeContentTypeParser('application/json');
  for (const type of ['application/json', '*']) {
    app.addContentTypeParser(type, { parseAs: 'string' }, (_req, body, done) => {
      try {
        done(null, parseJsonBody(body as string));
      } catch (err) {
        done(err as Error, undefined);
      }
    });
  }
  app.setErrorHandler((err: Error & { statusCode?: number }, req, reply) => {
    const status = err.statusCode ?? 500;
    if (status >= 400 && status < 500) {
      return reply.code(status).send({ error: err.message || 'bad_request' });
    }
    req.log.error({ err }, 'request failed');
    return reply.code(500).send({ error: 'internal_error' });
  });
  return app as unknown as FastifyInstance;
}
