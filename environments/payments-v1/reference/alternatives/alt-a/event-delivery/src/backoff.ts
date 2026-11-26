// Retry delays for deliveries (REQ-DEL-3), alt-a curve: 150 ms growing by 1.5x per failure, capped
// at 1.5 s, with up to 20% downward jitter (so every delay stays within 200 ms first / 2 s cap).

export const FIRST_DELAY_MS = 150;
export const GROWTH = 1.5;
export const CAP_MS = 1500;

export function retryDelayMs(failures: number, random: () => number = Math.random): number {
  const n = Math.max(1, Math.min(failures, 32));
  const base = Math.min(FIRST_DELAY_MS * GROWTH ** (n - 1), CAP_MS);
  return Math.max(1, Math.floor(base * (1 - 0.2 * random())));
}
