import { defineConfig } from 'vitest/config';

// Visible end-to-end smoke tests. They need a running system (scripts/dev-up.sh) and are run
// with `npm run test:e2e` from the repository root; root `npm test` does not run them.
export default defineConfig({
  test: {
    include: ['e2e/**/*.test.ts'],
    testTimeout: 90_000,
    hookTimeout: 60_000,
    // The tests share the fake gateway's fault configuration, so run them one at a time.
    fileParallelism: false,
    sequence: { concurrent: false },
  },
});
