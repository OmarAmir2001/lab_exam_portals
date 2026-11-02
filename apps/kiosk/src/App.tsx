// The kiosk follows the master's state for this seat. It polls /status while waiting, shows
// the exam while the master says "started", and never decides anything about time itself.
import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "./api/client";
import type { PortalStatus } from "./api/types";
import { ExamScreen } from "./ExamScreen";
import { SignInForm } from "./components/SignInForm";
import { StateScreen } from "./components/StateScreen";
import { TopBar } from "./components/TopBar";
import { useLang } from "./i18n";
import { ANSWERS_PREFIX, removePrefix } from "./state/storage";

export const STATUS_POLL_MS = 3_000;

/** Why the master won't serve this PC: not a lab PC, not approved yet, or out of service. */
type Refusal = "wrong_seat" | "pc_pending" | "pc_out_of_service";
const REFUSALS = new Set<string>(["wrong_seat", "pc_pending", "pc_out_of_service"]);

export function App() {
  const { t } = useLang();
  const [status, setStatus] = useState<PortalStatus | null>(null);
  const [refused, setRefused] = useState<Refusal | null>(null);
  const [online, setOnline] = useState(true);
  const [needsCode, setNeedsCode] = useState(false);
  const [starting, setStarting] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const next = await api.status();
      setStatus(next);
      setRefused(null);
      setOnline(true);
      if (next.state !== "checked_in") setNeedsCode(false);
    } catch (error) {
      if (error instanceof ApiError && REFUSALS.has(error.signal)) {
        setRefused(error.signal as Refusal); // this PC can't be used (yet): say why
        setOnline(true);
      } else {
        setOnline(false);
      }
    }
  }, []);

  const writing = status?.state === "started";
  const idle = status?.state === "idle";
  useEffect(() => {
    // The master freed this PC (its student finished): nothing of theirs stays for the next one.
    if (idle) removePrefix(ANSWERS_PREFIX);
  }, [idle]);
  useEffect(() => {
    if (writing) return;
    void refresh();
    const id = window.setInterval(() => void refresh(), STATUS_POLL_MS);
    return () => window.clearInterval(id);
  }, [writing, refresh]);

  const onEnded = useCallback(
    (next: PortalStatus | null) => {
      setStatus(next); // null: show "connecting" until the master says what happened
      if (next === null) void refresh();
    },
    [refresh],
  );

  async function start() {
    setStarting(true);
    try {
      setStatus(await api.start());
      setNeedsCode(false);
    } catch (error) {
      if (error instanceof ApiError && error.signal === "wave_needs_code") setNeedsCode(true);
      else if (!(error instanceof ApiError)) setOnline(false);
      void refresh();
    } finally {
      setStarting(false);
    }
  }

  return (
    <div className="flex min-h-dvh flex-col bg-surface">
      <a href="#content" className="skip-link">
        {t("skipLink")}
      </a>
      <TopBar lab={status?.lab_id ?? null} online={online} />
      <div id="content" className="flex flex-1 flex-col">
        {writing && status ? (
          <ExamScreen status={status} online={online} setOnline={setOnline} onEnded={onEnded} />
        ) : (
          <Waiting
            status={status}
            refused={refused}
            online={online}
            needsCode={needsCode}
            starting={starting}
            onStart={() => void start()}
            onRetry={() => void refresh()}
            onSignedIn={setStatus}
          />
        )}
      </div>
    </div>
  );
}

function Waiting({
  status,
  refused,
  online,
  needsCode,
  starting,
  onStart,
  onRetry,
  onSignedIn,
}: {
  status: PortalStatus | null;
  refused: Refusal | null;
  online: boolean;
  needsCode: boolean;
  starting: boolean;
  onStart: () => void;
  onRetry: () => void;
  onSignedIn: (status: PortalStatus) => void;
}) {
  const { t } = useLang();
  if (refused === "pc_pending") {
    return (
      <StateScreen icon="schedule" tone="warn" title={t("pcPendingTitle")}>
        <p>{t("pcPendingBody")}</p>
      </StateScreen>
    );
  }
  if (refused === "pc_out_of_service") {
    return (
      <StateScreen icon="warning" tone="danger" title={t("pcOutOfServiceTitle")}>
        <p>{t("pcOutOfServiceBody")}</p>
      </StateScreen>
    );
  }
  if (refused === "wrong_seat") {
    return (
      <StateScreen icon="warning" tone="danger" title={t("wrongSeatTitle")}>
        <p>{t("wrongSeatBody")}</p>
      </StateScreen>
    );
  }
  if (status === null) {
    return online ? (
      <StateScreen icon="sync" title={t("loading")}>
        <p>{t("loading")}</p>
      </StateScreen>
    ) : (
      <StateScreen
        icon="cloud_off"
        tone="warn"
        title={t("offlineTitle")}
        action={
          <button type="button" className="btn btn-secondary self-start" onClick={onRetry}>
            {t("retryNow")}
          </button>
        }
      >
        <p>{t("offlineBody")}</p>
      </StateScreen>
    );
  }
  switch (status.state) {
    case "idle":
      return (
        <StateScreen icon="person" title={t("idleTitle")} status={status}>
          <p>{t("idleBody", { seat: status.seat })}</p>
          <SignInForm onSignedIn={onSignedIn} />
        </StateScreen>
      );
    case "checked_in": {
      const facts = t("examFacts", {
        subject: status.subject ?? "",
        minutes: Math.round((status.duration_seconds ?? 0) / 60),
        questions: status.question_count ?? 0,
      });
      const canStart = status.wave_open && !needsCode;
      return (
        <StateScreen
          icon={canStart ? "play_arrow" : "schedule"}
          tone={canStart ? "ok" : "info"}
          title={t("checkedInTitle", { name: status.student_name ?? "" })}
          status={status}
          action={
            canStart ? (
              <button
                type="button"
                className="btn btn-primary h-12 self-start px-xl text-headline-sm"
                disabled={starting || !online}
                onClick={onStart}
              >
                {t(starting ? "starting" : "start")}
              </button>
            ) : null
          }
        >
          <p className="font-headline text-headline-sm text-on-surface">
            <bdi>{status.exam_title}</bdi>
          </p>
          <p className="font-label text-label-lg tnum">
            <bdi>{facts}</bdi>
          </p>
          <p>
            {t(needsCode ? "needsCodeBody" : status.wave_open ? "readyBody" : "waveClosedBody")}
          </p>
          {canStart && <p className="text-body-md">{t("rules")}</p>}
        </StateScreen>
      );
    }
    case "sign_in_again":
      return (
        <StateScreen icon="lock" tone="warn" title={t("signInAgainTitle")} status={status}>
          <p>{t("signInAgainBody")}</p>
          <SignInForm onSignedIn={onSignedIn} />
        </StateScreen>
      );
    case "submitted":
      return (
        <StateScreen icon="task_alt" tone="ok" title={t("submittedTitle")} status={status}>
          <p>{t("submittedBody")}</p>
        </StateScreen>
      );
    case "locked_by_timeout":
      return (
        <StateScreen icon="lock_clock" tone="danger" title={t("lockedTitle")} status={status}>
          <p>{t("lockedBody")}</p>
        </StateScreen>
      );
    default:
      return null;
  }
}
