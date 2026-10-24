// The only place that talks to the master. Same origin, short timeouts, no retries here: the
// callers decide (the answer queue retries; status polling just tries again on its next tick).
import type { Answer, AnswerSaved, PaperView, PortalStatus, TimeView } from "./types";

const TIMEOUT_MS = 8_000;

/** The master answered with a refusal; `signal` is its stable code (e.g. "time_up"). */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly signal: string,
  ) {
    super(signal);
    this.name = "ApiError";
  }
}

/** The master could not be reached (network down, master restarting, timeout). */
export class Offline extends Error {
  constructor() {
    super("offline");
    this.name = "Offline";
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? null : JSON.stringify(body),
      cache: "no-store",
      credentials: "same-origin",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    throw new Offline();
  }
  if (!response.ok) {
    const signal = await response
      .json()
      .then((data: { signal?: unknown }) => (typeof data.signal === "string" ? data.signal : null))
      .catch(() => null);
    if (signal === null) throw new Offline(); // not the master speaking (proxy, restart)
    throw new ApiError(response.status, signal);
  }
  return (await response.json()) as T;
}

export const api = {
  status: () => call<PortalStatus>("GET", "/api/portal/status"),
  signIn: (studentId: string, password: string) =>
    call<PortalStatus>("POST", "/api/portal/sign-in", { student_id: studentId, password }),
  start: () => call<PortalStatus>("POST", "/api/portal/start"),
  paper: () => call<PaperView>("GET", "/api/portal/exam"),
  time: () => call<TimeView>("GET", "/api/portal/time"),
  submit: () => call<PortalStatus>("POST", "/api/portal/submit"),
  save: (questionId: string, seq: number, answer: Answer) =>
    call<AnswerSaved>("PUT", `/api/portal/answers/${encodeURIComponent(questionId)}`, {
      seq,
      answer,
    }),
};

export const imageUrl = (sha256: string) => `/api/portal/images/${sha256}`;
