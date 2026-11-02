// A small in-memory lab master for component tests: the same routes and refusals as the real
// portal API, with switches for "offline" and "time is up". Sample data is made here, at test
// time (no fixtures with real students or keys).
import type { Answer, PaperView, PortalState, PortalStatus, Question } from "../api/types";

export interface Saved {
  questionId: string;
  seq: number;
  answer: Answer;
}

export const QUESTIONS: Question[] = [
  {
    type: "mcq",
    id: "q1",
    version: 1,
    subject: "CS101",
    chapter: 1,
    difficulty: "easy",
    dir: "ltr",
    text: "Which part of the CPU does arithmetic?",
    points: 1,
    selection: "single",
    scoring: "all_or_nothing",
    options: [
      { id: "o1a1", text: "The ALU" },
      { id: "o1b2", text: "The cache" },
      { id: "o1c3", text: "The clock" },
    ],
  },
  {
    type: "true_false",
    id: "q2",
    version: 1,
    subject: "CS101",
    chapter: 1,
    difficulty: "easy",
    dir: "ltr",
    text: "RAM keeps its contents without power.",
    points: 1,
  },
  {
    type: "word_bank",
    id: "q3",
    version: 1,
    subject: "CS101",
    chapter: 2,
    difficulty: "medium",
    dir: "rtl",
    text: "الحلقة [1] تكرر الأوامر، والمتغير [2] يخزن قيمة.",
    points: 2,
    allow_reuse: false,
    scoring: "per_blank",
    bank: [
      { id: "w1aa", text: "for" },
      { id: "w2bb", text: "x" },
      { id: "w3cc", text: "print" },
    ],
  },
];

export class FakeMaster {
  state: PortalState = "idle";
  waveOpen = false;
  offline = false;
  wrongSeat = false;
  pcState: "pc_pending" | "pc_out_of_service" | null = null;
  remainingMs = 45 * 60_000;
  saved: Saved[] = [];
  submitted = false;
  /** Student ID -> exam password the fake accepts (made up here). */
  passwords: Record<string, string> = { "20240189": "ABCD-EFGH" };
  signInRefusal: string | null = null;
  /** This browser no longer holds the exam: status says so and exam calls are refused. */
  signInAgain = false;

  status(): PortalStatus {
    const base: PortalStatus = {
      seat: 7,
      pc_address: "10.0.0.17",
      lab_id: "lab-101",
      server_now: "2026-10-21T08:00:00Z",
      state: this.state,
      wave_open: this.waveOpen,
    };
    if (this.state === "idle") return base;
    return {
      ...base,
      student_id: "20240189",
      student_name: "سارة أحمد",
      exam_title: "CS101 Midterm",
      subject: "CS101",
      duration_seconds: 3600,
      question_count: 3,
      wave: 1,
      remaining_ms: this.state === "started" ? this.remainingMs : null,
    };
  }

  paper(): PaperView {
    const answers: PaperView["answers"] = {};
    for (const s of this.saved) answers[s.questionId] = { answer: s.answer, seq: s.seq };
    return {
      questions: QUESTIONS,
      answers,
      last_seq: Math.max(0, ...this.saved.map((s) => s.seq)),
      remaining_ms: this.remainingMs,
      deadline: "2026-10-21T09:00:00Z",
      server_now: "2026-10-21T08:00:00Z",
    };
  }

  fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    if (this.offline) throw new TypeError("Failed to fetch");
    const url = String(input);
    const method = init?.method ?? "GET";
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    const refuse = (signal: string, status = 409) => json({ signal }, status);

    if (this.wrongSeat) return refuse("wrong_seat", 403);
    if (this.pcState) return refuse(this.pcState, 403);
    if (this.signInAgain && url.endsWith("/sign-in") && method === "POST") {
      this.signInAgain = false;
      return json(this.status());
    }
    if (this.signInAgain && url.endsWith("/status")) {
      return json({ ...this.status(), state: "sign_in_again", student_id: undefined });
    }
    if (this.signInAgain) return refuse("sign_in_again", 401);
    if (url.endsWith("/status")) return json(this.status());
    if (url.endsWith("/sign-in") && method === "POST") {
      if (this.signInRefusal) return refuse(this.signInRefusal, 409);
      const body = JSON.parse(String(init?.body)) as { student_id: string; password: string };
      if (this.state !== "idle") return refuse("seat_taken");
      if (this.passwords[body.student_id] !== body.password) {
        return refuse("wrong_credentials", 401);
      }
      this.state = "checked_in";
      return json(this.status());
    }
    if (url.endsWith("/start") && method === "POST") {
      if (!this.waveOpen) return refuse("wave_not_open");
      this.state = "started";
      return json(this.status());
    }
    if (url.endsWith("/exam")) {
      return this.state === "started" ? json(this.paper()) : refuse("not_started");
    }
    if (url.endsWith("/time")) {
      return json({ state: this.state, remaining_ms: this.remainingMs, server_now: "now" });
    }
    if (url.includes("/answers/") && method === "PUT") {
      if (this.state !== "started") return refuse("time_up");
      const questionId = decodeURIComponent(url.split("/answers/")[1] ?? "");
      const body = JSON.parse(String(init?.body)) as { seq: number; answer: Answer };
      this.saved = this.saved.filter((s) => s.questionId !== questionId);
      this.saved.push({ questionId, seq: body.seq, answer: body.answer });
      return json({ signal: "saved", seq: body.seq, remaining_ms: this.remainingMs });
    }
    if (url.endsWith("/submit") && method === "POST") {
      this.state = "submitted";
      this.submitted = true;
      return json(this.status());
    }
    return refuse("not_found", 404);
  };
}
