// inventory-service entry point (reference implementation; see reference/README.md).

import { loadConfig } from './config.js';
import { startService } from './service.js';

const service = await startService(loadConfig());

let shuttingDown = false;
async function shutdown(signal: string) {
  if (shuttingDown) return;
  shuttingDown = true;
  service.app.log.info({ signal }, 'shutting down');
  try {
    await service.stop();
    process.exit(0);
  } catch (err) {
    service.app.log.error({ err }, 'shutdown failed');
    process.exit(1);
  }
}
process.on('SIGTERM', () => void shutdown('SIGTERM'));
process.on('SIGINT', () => void shutdown('SIGINT'));
