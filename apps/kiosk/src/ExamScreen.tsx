// The exam while the master says "started": load the paper, autosave through the answer queue,
// keep the countdown anchored to the master, and hand back to App when the master says it ended.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, Offline, api } from "./api/client";
import type { Answer, PaperView, PortalStatus } from "./api/types";
import { ControlBar } from "./components/ControlBar";
import { Hud } from "./components/Hud";
import { Matrix, SeatCard } from "./components/Matrix";
import type { CellInfo } from "./components/Matrix";
import { Previews } from "./components/Previews";
import { QuestionCard } from "./components/QuestionCard";
import { ReviewDialog } from "./components/ReviewDialog";
import { StateScreen } from "./components/StateScreen";
import { Icon } from "./components/Icon";
import { useLang } from "./i18n";
import { isAnswered } from "./questions/registry";
import { AnswerQueue } from "./state/answerQueue";
import type { QueueSnapshot } from "./state/answerQueue";
import { Countdown } from "./state/countdown";
import { ANSWERS_PREFIX, readJson, writeJson } from "./state/storage";

const PAPER_RETRY_MS = 3_000;
const TIME_SYNC_MS = 10_000;
const TIME_SYNC_AT_ZERO_MS = 2_000;
const TICK_MS = 250;

export interface ExamProps {
  status: PortalStatus;
  online: boolean;
  setOnline: (online: boolean) => void;
  /** The master says this student is no longer writing (submitted, locked, moved). */
  onEnded: (status: PortalStatus | null) => void;
}

export function ExamScreen(props: ExamProps) {
  const { t } = useLang();
  const { setOnline, onEnded } = props;
  const [paper, setPaper] = useState<PaperView | null>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    async function load() {
      try {
        const loaded = await api.paper();
        if (!stopped) {
          setPaper(loaded);
          setOnline(true);
        }
      } catch (error) {
        if (stopped) return;
        if (error instanceof ApiError && error.status < 500) {
          onEnded(null); // not writing any more: App asks the master what happened
          return;
        }
        setOnline(false);
        timer = window.setTimeout(load, PAPER_RETRY_MS);
      }
    }
    void load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [setOnline, onEnded]);

  if (paper === null) {
    return (
      <StateScreen icon="hourglass_top" title={t("loading")} status={props.status}>
        <p>{props.online ? t("loading") : t("offlineBody")}</p>
      </StateScreen>
    );
  }
  return <Exam {...props} paper={paper} />;
}

function Exam({ status, online, setOnline, onEnded, paper }: ExamProps & { paper: PaperView }) {
  const { t } = useLang();
  const questions = paper.questions;
  const storageKey = `${ANSWERS_PREFIX}${status.lab_id}:${status.student_id}:${paper.deadline}`;
  const uiKey = `${storageKey}:ui`;

  const ended = useRef(false);
  const end = useCallback(
    (next: PortalStatus | null) => {
      if (ended.current) return;
      ended.current = true;
      onEnded(next);
    },
    [onEnded],
  );

  const [countdown] = useState(() => {
    const clock = new Countdown();
    clock.anchor(paper.remaining_ms);
    return clock;
  });
  const [remaining, setRemaining] = useState(paper.remaining_ms);

  const [save, setSave] = useState<QueueSnapshot>({
    state: "saved",
    pending: 0,
    lastSavedAt: null,
    rejected: [],
  });
  const [queue] = useState(
    () =>
      new AnswerQueue({
        storageKey,
        serverSeq: paper.last_seq,
        serverAnswers: paper.answers,
        send: api.save,
        onChange: (snapshot) => {
          setSave(snapshot);
          if (snapshot.state === "retrying") setOnline(false);
          else if (snapshot.state === "saved") setOnline(true);
        },
        onClosed: () => end(null),
        onRemaining: (ms) => countdown.anchor(ms),
      }),
  );
  const [answers, setAnswers] = useState<Record<string, Answer>>(() => ({
    ...Object.fromEntries(Object.entries(paper.answers).map(([id, saved]) => [id, saved.answer])),
    ...queue.localAnswers(),
  }));
  useEffect(() => {
    void queue.flush(); // answers kept on this PC from before a reload
  }, [queue]);

  // Where the student was and what they flagged survive a reload (this PC only; flags are a
  // personal reminder, the master does not need them).
  const savedUi = useMemo(() => readJson<{ current?: number; flags?: string[] }>(uiKey), [uiKey]);
  const [current, setCurrent] = useState(() =>
    Math.min(Math.max(savedUi?.current ?? 0, 0), Math.max(questions.length - 1, 0)),
  );
  const [flags, setFlags] = useState<Set<string>>(() => new Set(savedUi?.flags ?? []));
  useEffect(() => {
    writeJson(uiKey, { current, flags: [...flags] });
  }, [uiKey, current, flags]);

  // Countdown display and time sync with the master.
  useEffect(() => {
    const id = window.setInterval(() => setRemaining(countdown.remainingMs()), TICK_MS);
    return () => window.clearInterval(id);
  }, [countdown]);
  const atZero = remaining <= 0;
  useEffect(() => {
    let stopped = false;
    async function sync() {
      try {
        const view = await api.time();
        if (stopped) return;
        setOnline(true);
        if (view.state !== "started") {
          queue.close(view.state);
          return;
        }
        if (view.remaining_ms !== undefined && view.remaining_ms !== null) {
          countdown.anchor(view.remaining_ms);
        }
      } catch (error) {
        if (!stopped && error instanceof Offline) setOnline(false);
      }
    }
    const id = window.setInterval(sync, atZero ? TIME_SYNC_AT_ZERO_MS : TIME_SYNC_MS);
    if (atZero) void sync();
    return () => {
      stopped = true;
      window.clearInterval(id);
    };
  }, [atZero, countdown, queue, setOnline]);

  const cells: CellInfo[] = questions.map((question) => ({
    question,
    answered: isAnswered(question, answers[question.id]),
    flagged: flags.has(question.id),
  }));

  const go = useCallback(
    (index: number) => {
      setCurrent(Math.min(Math.max(index, 0), questions.length - 1));
      window.scrollTo({ top: 0 });
    },
    [questions.length],
  );

  const [reviewing, setReviewing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitFailed, setSubmitFailed] = useState(false);

  async function submit() {
    setSubmitting(true);
    setSubmitFailed(false);
    await queue.flush();
    try {
      const result = await api.submit();
      end(result);
      queue.close("submitted");
    } catch (error) {
      if (error instanceof ApiError && error.signal === "sign_in_again") {
        onEnded(null); // the waiting screen asks the student to sign in again; answers stay queued
        return;
      }
      if (error instanceof ApiError && error.status < 500) {
        queue.close(error.signal);
        return;
      }
      setSubmitFailed(true);
      setOnline(false);
    } finally {
      setSubmitting(false);
    }
  }

  const question = questions[current];
  if (question === undefined) return null;
  const rejectedNumbers = save.rejected
    .map((id) => questions.findIndex((q) => q.id === id) + 1)
    .filter((n) => n > 0);

  return (
    <>
      <Hud
        status={status}
        remainingMs={remaining}
        totalMs={(status.duration_seconds ?? 0) * 1000}
        save={save}
      />
      <div className="mx-auto grid w-full max-w-[1720px] flex-1 grid-cols-1 gap-lg px-gutter py-md lg:grid-cols-12">
        <aside className="flex flex-col gap-md lg:col-span-3">
          <Matrix cells={cells} current={current} onJump={go} />
          <SeatCard status={status} online={online} save={save} />
        </aside>
        <main className="flex flex-col gap-lg lg:col-span-9">
          {!online && (
            <p className="alert alert-warn" role="alert">
              <Icon name="cloud_off" />
              {t("retrying", { count: save.pending })}
            </p>
          )}
          {rejectedNumbers.map((n) => (
            <p key={n} className="alert alert-danger" role="alert">
              <Icon name="error" />
              {t("rejected", { n })}
            </p>
          ))}
          <QuestionCard
            question={question}
            number={current + 1}
            answer={answers[question.id]}
            onChange={(answer) => {
              setAnswers((all) => ({ ...all, [question.id]: answer }));
              queue.enqueue(question.id, answer);
            }}
          />
          <Previews cells={cells} current={current} onJump={go} />
        </main>
      </div>
      <ControlBar
        number={current + 1}
        total={questions.length}
        flagged={flags.has(question.id)}
        save={save}
        onFlag={() =>
          setFlags((all) => {
            const next = new Set(all);
            if (next.has(question.id)) next.delete(question.id);
            else next.add(question.id);
            return next;
          })
        }
        onPrevious={() => go(current - 1)}
        onNext={() => {
          void queue.flush();
          go(current + 1);
        }}
        onFinish={() => {
          setSubmitFailed(false);
          setReviewing(true);
          void queue.flush();
        }}
      />
      <ReviewDialog
        open={reviewing}
        cells={cells}
        pending={save.pending}
        submitting={submitting}
        failed={submitFailed}
        onJump={go}
        onClose={() => setReviewing(false)}
        onSubmit={() => void submit()}
      />
    </>
  );
}
