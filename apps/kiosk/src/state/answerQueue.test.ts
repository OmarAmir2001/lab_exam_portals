import { ApiError, Offline } from "../api/client";
import type { Answer, AnswerSaved } from "../api/types";
import { AnswerQueue } from "./answerQueue";
import type { QueueOptions, QueueSnapshot } from "./answerQueue";

const KEY = "momtahan:answers:test";
const tf = (value: boolean): Answer => ({ type: "true_false", value });

function setup(send: QueueOptions["send"], extra: Partial<QueueOptions> = {}) {
  const timers: (() => void)[] = [];
  const snapshots: QueueSnapshot[] = [];
  const closed: string[] = [];
  const remaining: number[] = [];
  const queue = new AnswerQueue({
    storageKey: KEY,
    serverSeq: 0,
    serverAnswers: {},
    send,
    onChange: (s) => snapshots.push(s),
    onClosed: (signal) => closed.push(signal),
    onRemaining: (ms) => remaining.push(ms),
    retryDelaysMs: [10],
    setTimer: (fn) => timers.push(fn),
    ...extra,
  });
  return { queue, timers, snapshots, closed, remaining };
}

const ok = (seq: number): AnswerSaved => ({ signal: "saved", seq, remaining_ms: 1_000 });

describe("answer queue", () => {
  it("numbers every change and sends it at once", async () => {
    const sent: [string, number][] = [];
    const { queue, remaining } = setup(async (id, seq) => {
      sent.push([id, seq]);
      return ok(seq);
    });
    queue.enqueue("q1", tf(true));
    await queue.flush();
    queue.enqueue("q2", tf(false));
    await queue.flush();
    expect(sent).toEqual([
      ["q1", 1],
      ["q2", 2],
    ]);
    expect(queue.snapshot().state).toBe("saved");
    expect(remaining).toEqual([1_000, 1_000]);
  });

  it("keeps only the newest answer per question while the master is away, then retries", async () => {
    let up = false;
    const sent: [string, number, Answer][] = [];
    const { queue, timers } = setup(async (id, seq, answer) => {
      if (!up) throw new Offline();
      sent.push([id, seq, answer]);
      return ok(seq);
    });
    queue.enqueue("q1", tf(true));
    await queue.flush();
    expect(queue.snapshot()).toMatchObject({ state: "retrying", pending: 1 });
    queue.enqueue("q1", tf(false)); // changed their mind while offline
    await queue.flush();
    expect(JSON.parse(window.localStorage.getItem(KEY) ?? "{}").pending.q1.seq).toBe(2);

    up = true;
    timers.shift()?.();
    await queue.flush();
    expect(sent).toEqual([["q1", 2, tf(false)]]);
    expect(queue.snapshot()).toMatchObject({ state: "saved", pending: 0 });
  });

  it("survives a reload: unconfirmed answers come back, confirmed ones do not", () => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify({
        seq: 7,
        pending: { q1: { seq: 7, answer: tf(true) }, q2: { seq: 3, answer: tf(true) } },
      }),
    );
    const { queue } = setup(async (_id, seq) => ok(seq), {
      serverSeq: 5,
      serverAnswers: { q2: { seq: 5 } }, // the master already has a newer q2
    });
    expect(Object.keys(queue.localAnswers())).toEqual(["q1"]);
    queue.enqueue("q3", tf(false));
    expect(JSON.parse(window.localStorage.getItem(KEY) ?? "{}").seq).toBe(8);
  });

  it("stops and forgets the local copy when the master says time is up", async () => {
    const { queue, closed } = setup(async () => {
      throw new ApiError(409, "time_up");
    });
    queue.enqueue("q1", tf(true));
    await queue.flush();
    expect(closed).toEqual(["time_up"]);
    expect(queue.snapshot().state).toBe("closed");
    expect(window.localStorage.getItem(KEY)).toBeNull();
    queue.enqueue("q1", tf(false)); // ignored once closed
    expect(queue.snapshot().pending).toBe(0);
  });

  it("reports an answer the master refuses for good and carries on with the rest", async () => {
    const sent: string[] = [];
    const { queue } = setup(async (id, seq) => {
      if (id === "bad") throw new ApiError(422, "invalid_answer");
      sent.push(id);
      return ok(seq);
    });
    queue.enqueue("bad", tf(true));
    queue.enqueue("good", tf(true));
    await queue.flush();
    expect(sent).toEqual(["good"]);
    expect(queue.snapshot()).toMatchObject({ state: "saved", rejected: ["bad"] });
  });

  it("keeps an answer while this PC must sign in again, then sends it", async () => {
    let signedIn = false;
    const sent: string[] = [];
    const { queue, timers } = setup(async (id, seq) => {
      if (!signedIn) throw new ApiError(401, "sign_in_again");
      sent.push(id);
      return ok(seq);
    });
    queue.enqueue("q1", tf(true));
    await queue.flush();
    expect(queue.snapshot()).toMatchObject({ state: "retrying", rejected: [] });
    signedIn = true;
    timers.shift()?.();
    await queue.flush();
    expect(sent).toEqual(["q1"]);
    expect(queue.snapshot().state).toBe("saved");
  });
});
