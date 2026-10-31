// Display only: the master owns the time. The kiosk shows the last remaining_ms it heard,
// counted down with the PC's monotonic clock, and re-anchors on every answer from the master.

export type Tone = "calm" | "amber" | "crimson";

export const AMBER_MS = 15 * 60_000;
export const CRIMSON_MS = 5 * 60_000;

/** Caution at 15 minutes left and critical at 5 (DESIGN.md), scaled down for short exams so a
 * 15-minute exam isn't amber from its first second: at most a third / a sixth of the time. */
export function toneFor(remainingMs: number, totalMs: number): Tone {
  const amber = totalMs > 0 ? Math.min(AMBER_MS, totalMs / 3) : AMBER_MS;
  const crimson = totalMs > 0 ? Math.min(CRIMSON_MS, totalMs / 6) : CRIMSON_MS;
  if (remainingMs <= crimson) return "crimson";
  if (remainingMs <= amber) return "amber";
  return "calm";
}

/** 14:29, or 1:05:00 for an hour or more. Rounds up so 0:00 means the time is really up. */
export function formatClock(remainingMs: number): string {
  const total = Math.max(0, Math.ceil(remainingMs / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

export class Countdown {
  private remaining = 0;
  private anchoredAt = 0;

  constructor(private readonly now: () => number = () => performance.now()) {}

  anchor(remainingMs: number): void {
    this.remaining = remainingMs;
    this.anchoredAt = this.now();
  }

  remainingMs(): number {
    return Math.max(0, this.remaining - (this.now() - this.anchoredAt));
  }
}
