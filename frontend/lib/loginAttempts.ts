// Limits wrong operator passwords per address. Kept in memory: the console runs
// as one process, and a restart only clears the counts.

const MAX_WRONG = 5;
const WINDOW_MS = 15 * 60 * 1000;

interface Attempts {
  wrong: number;
  since: number;
}

const attempts = new Map<string, Attempts>();

export function isBlocked(address: string): boolean {
  const entry = attempts.get(address);
  if (!entry || Date.now() - entry.since >= WINDOW_MS) return false;
  return entry.wrong >= MAX_WRONG;
}

export function recordWrong(address: string): void {
  const now = Date.now();
  attempts.forEach((entry, key) => {
    if (now - entry.since >= WINDOW_MS) attempts.delete(key);
  });
  const entry = attempts.get(address) ?? { wrong: 0, since: now };
  attempts.set(address, { ...entry, wrong: entry.wrong + 1 });
}

export function clearAttempts(address: string): void {
  attempts.delete(address);
}
