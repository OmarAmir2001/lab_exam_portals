// Autosave. Every change gets the next per-student sequence number and is sent at once; the
// newest unconfirmed answer per question is kept (in memory and in localStorage) until the
// master confirms it, and retried with backoff while the master cannot be reached. Writes are
// idempotent on the master (an older seq is ignored), so a retry can never undo a newer answer.
import { ApiError, Offline } from "../api/client";
import type { Answer, AnswerSaved } from "../api/types";
import { readJson, remove, writeJson } from "./storage";

export type SaveState = "saved" | "saving" | "retrying" | "closed";

export interface QueueSnapshot {
  state: SaveState;
  pending: number;
  lastSavedAt: Date | null;
  /** Answers the master refused for good (e.g. a malformed answer): shown, never retried. */
  rejected: string[];
}

interface Entry {
  seq: number;
  answer: Answer;
}

interface Persisted {
  seq: number;
  pending: Record<string, Entry>;
}

export interface QueueOptions {
  storageKey: string;
  /** The highest seq the master already holds (PaperView.last_seq). */
  serverSeq: number;
  /** Seq of the answer the master holds for each question. */
  serverAnswers: Record<string, { seq: number }>;
  send: (questionId: string, seq: number, answer: Answer) => Promise<AnswerSaved>;
  onChange: (snapshot: QueueSnapshot) => void;
  /** The master says the student can no longer write (time up, already submitted). */
  onClosed: (signal: string) => void;
  /** Every confirmation carries the master's remaining time. */
  onRemaining: (remainingMs: number) => void;
  retryDelaysMs?: readonly number[];
  setTimer?: (fn: () => void, ms: number) => unknown;
}

const RETRY_DELAYS_MS = [500, 1_000, 2_000, 4_000, 8_000] as const;
const CLOSING_SIGNALS = new Set(["time_up", "already_finished", "not_started", "not_checked_in"]);
/** Refusals that end once the student signs in again on this PC: never drop the answer. */
const RETRY_SIGNALS = new Set(["sign_in_again"]);

export class AnswerQueue {
  private seq: number;
  private readonly pending = new Map<string, Entry>();
  private draining: Promise<void> | null = null;
  private waiting = false;
  private attempt = 0;
  private closed = false;
  private lastSavedAt: Date | null = null;
  private readonly rejected: string[] = [];

  constructor(private readonly options: QueueOptions) {
    this.seq = options.serverSeq;
    const saved = readJson<Persisted>(options.storageKey);
    if (saved && Number.isInteger(saved.seq)) {
      this.seq = Math.max(this.seq, saved.seq);
      for (const [questionId, entry] of Object.entries(saved.pending ?? {})) {
        const held = options.serverAnswers[questionId]?.seq ?? 0;
        if (entry.seq > held) this.pending.set(questionId, entry);
      }
    }
  }

  /** Unconfirmed local answers, newer than what the master sent with the paper. */
  localAnswers(): Record<string, Answer> {
    return Object.fromEntries([...this.pending].map(([id, entry]) => [id, entry.answer]));
  }

  snapshot(): QueueSnapshot {
    let state: SaveState = "saved";
    if (this.closed) state = "closed";
    else if (this.waiting) state = "retrying";
    else if (this.pending.size > 0) state = "saving";
    return {
      state,
      pending: this.pending.size,
      lastSavedAt: this.lastSavedAt,
      rejected: [...this.rejected],
    };
  }

  enqueue(questionId: string, answer: Answer): void {
    if (this.closed) return;
    this.seq += 1;
    this.pending.set(questionId, { seq: this.seq, answer });
    this.persist();
    this.changed();
    void this.flush();
  }

  /**
   * Send everything now (e.g. before submitting) instead of waiting for a retry. Resolves when
   * the queue is empty or the master is unreachable; concurrent callers share one drain.
   */
  flush(): Promise<void> {
    if (this.closed) return Promise.resolve();
    this.draining ??= this.drain().finally(() => {
      this.draining = null;
    });
    return this.draining;
  }

  private async drain(): Promise<void> {
    this.waiting = false;
    for (;;) {
      const next = this.pending.entries().next();
      if (next.done) break;
      const [questionId, entry] = next.value;
      try {
        const saved = await this.options.send(questionId, entry.seq, entry.answer);
        this.attempt = 0;
        this.lastSavedAt = new Date();
        if (this.pending.get(questionId)?.seq === entry.seq) this.pending.delete(questionId);
        this.persist();
        this.options.onRemaining(saved.remaining_ms);
        this.changed();
      } catch (error) {
        if (error instanceof ApiError && CLOSING_SIGNALS.has(error.signal)) {
          this.close(error.signal);
          return;
        }
        if (error instanceof ApiError && RETRY_SIGNALS.has(error.signal)) {
          // This browser must sign in again: keep the answer and send it once that's done.
          this.scheduleRetry();
          return;
        }
        if (error instanceof ApiError && error.status < 500) {
          // A refusal that cannot change on retry (invalid answer, unknown question).
          if (this.pending.get(questionId)?.seq === entry.seq) this.pending.delete(questionId);
          this.rejected.push(questionId);
          this.persist();
          this.changed();
          continue;
        }
        if (!(error instanceof Offline) && !(error instanceof ApiError)) throw error;
        this.scheduleRetry();
        return;
      }
    }
  }

  /** The exam is over for this student: stop sending and forget the local copy. */
  close(signal: string): void {
    if (this.closed) return;
    this.closed = true;
    this.pending.clear();
    remove(this.options.storageKey);
    this.changed();
    this.options.onClosed(signal);
  }

  private scheduleRetry(): void {
    const delays = this.options.retryDelaysMs ?? RETRY_DELAYS_MS;
    const delay = delays[Math.min(this.attempt, delays.length - 1)] ?? 1_000;
    this.attempt += 1;
    this.waiting = true;
    this.changed();
    const setTimer = this.options.setTimer ?? ((fn, ms) => window.setTimeout(fn, ms));
    setTimer(() => void this.flush(), delay);
  }

  private persist(): void {
    if (this.pending.size === 0) {
      writeJson(this.options.storageKey, { seq: this.seq, pending: {} } satisfies Persisted);
      return;
    }
    writeJson(this.options.storageKey, {
      seq: this.seq,
      pending: Object.fromEntries(this.pending),
    } satisfies Persisted);
  }

  private changed(): void {
    this.options.onChange(this.snapshot());
  }
}
