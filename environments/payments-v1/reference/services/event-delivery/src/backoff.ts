// Retry backoff for deliveries (REQ-DEL-3): starts at 100 ms (at most 200 ms), doubles, and is
// capped at 2 s. Jitter only shortens a delay, so the bounds hold for every attempt.

export const BACKOFF_INITIAL_MS = 100;
export const BACKOFF_CAP_MS = 2000;

/** Delay before the next attempt after `failures` consecutive failed attempts (1-based). */
export function backoffMs(failures: number, random: () => number = Math.random): number {
  const exp = Math.min(Math.max(failures - 1, 0), 16);
  const base = Math.min(BACKOFF_INITIAL_MS * 2 ** exp, BACKOFF_CAP_MS);
  // Up to 25% downward jitter spreads retries of many failing lanes.
  return Math.max(1, Math.round(base * (1 - 0.25 * random())));
}
