// The exam HUD under the top bar: who and where, the save status, and the master's countdown.
import { useEffect, useRef, useState } from "react";
import type { PortalStatus } from "../api/types";
import { clockTime, useLang } from "../i18n";
import type { QueueSnapshot } from "../state/answerQueue";
import { formatClock, toneFor } from "../state/countdown";
import type { Tone } from "../state/countdown";
import { Icon } from "./Icon";

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => Array.from(word)[0] ?? "")
    .join("")
    .toUpperCase();
}

export function Hud({
  status,
  remainingMs,
  totalMs,
  save,
}: {
  status: PortalStatus;
  remainingMs: number;
  totalMs: number;
  save: QueueSnapshot;
}) {
  const { t } = useLang();
  const name = status.student_name ?? "";
  return (
    <section className="bg-surface-container px-gutter py-sm shadow-panel">
      <div className="mx-auto flex max-w-[1720px] flex-wrap items-center justify-between gap-md">
        <div className="flex min-w-0 items-center gap-md">
          <span
            className="flex size-10 shrink-0 items-center justify-center rounded-full bg-primary-container font-headline text-headline-sm text-on-primary"
            aria-hidden="true"
          >
            {initials(name)}
          </span>
          <div className="flex min-w-0 flex-col">
            <div className="flex flex-wrap items-center gap-xs">
              <h1 className="font-headline text-headline-sm text-on-surface">
                <bdi>{status.exam_title}</bdi>
              </h1>
              {status.subject && (
                <span className="rounded-xs bg-surface-high px-xs py-0.5 font-mono text-label-sm text-on-surface-variant">
                  {status.subject}
                </span>
              )}
            </div>
            <p className="flex flex-wrap items-center gap-x-sm text-label-md text-on-surface-variant">
              <span className="font-semibold text-on-surface">
                <bdi>{name}</bdi>{" "}
                <span className="tnum">({t("studentId", { id: status.student_id ?? "" })})</span>
              </span>
              <span aria-hidden="true">•</span>
              <span className="font-mono">
                {t("seatLine", { seat: status.seat, lab: status.lab_id })}
              </span>
              <span aria-hidden="true">•</span>
              <span className="font-mono text-secondary" dir="ltr">
                {t("pcLine", { address: status.pc_address })}
              </span>
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-lg">
          <SavePill save={save} />
          <Timer remainingMs={remainingMs} totalMs={totalMs} />
        </div>
      </div>
    </section>
  );
}

export function SavePill({ save }: { save: QueueSnapshot }) {
  const { t, lang } = useLang();
  const time = save.lastSavedAt ? clockTime(save.lastSavedAt, lang) : null;
  const view = {
    saved: {
      icon: "cloud_done",
      dot: "bg-ok",
      text: time ? t("savedAt", { time }) : t("savedAll"),
    },
    saving: { icon: "cloud_sync", dot: "bg-secondary", text: t("saving") },
    retrying: { icon: "cloud_off", dot: "bg-warn", text: t("retrying", { count: save.pending }) },
    closed: { icon: "lock", dot: "bg-outline", text: t("closed") },
  }[save.state];
  return (
    <div
      role="status"
      className={`flex items-center gap-xs rounded-full px-md py-xs shadow-panel ${
        save.state === "retrying"
          ? "border border-warn-border bg-warn-bg text-warn"
          : "bg-surface-lowest text-on-surface"
      }`}
    >
      <span className={`size-2.5 rounded-full ${view.dot}`} aria-hidden="true" />
      <span className="text-label-md font-medium">{view.text}</span>
      <Icon name={view.icon} className="text-secondary" />
    </div>
  );
}

const TONE_CLASSES: Record<Tone, { box: string; ink: string }> = {
  calm: { box: "bg-surface-lowest", ink: "text-primary" },
  amber: { box: "border border-warn-border bg-warn-bg", ink: "text-warn" },
  crimson: { box: "border border-danger-border bg-danger-bg", ink: "text-danger" },
};

export function Timer({ remainingMs, totalMs }: { remainingMs: number; totalMs: number }) {
  const { t } = useLang();
  const tone = toneFor(remainingMs);
  const classes = TONE_CLASSES[tone];
  const left = totalMs > 0 ? Math.max(0, Math.min(100, (remainingMs / totalMs) * 100)) : 0;

  // Say it once when a threshold is crossed, not every second.
  const [notice, setNotice] = useState("");
  const previous = useRef<Tone>(tone);
  useEffect(() => {
    if (tone !== previous.current) {
      if (tone === "amber") setNotice(t("timerAmber"));
      if (tone === "crimson") setNotice(t("timerCrimson"));
      previous.current = tone;
    }
  }, [tone, t]);

  return (
    <div className={`flex items-center gap-sm rounded-lg px-md py-xs shadow-panel ${classes.box}`}>
      <span className={`relative flex size-9 items-center justify-center ${classes.ink}`}>
        <svg
          viewBox="0 0 36 36"
          className="absolute inset-0 size-full -rotate-90"
          aria-hidden="true"
        >
          <circle
            cx="18"
            cy="18"
            r="15.9"
            fill="none"
            stroke="currentColor"
            strokeOpacity="0.15"
            strokeWidth="3"
          />
          <circle
            cx="18"
            cy="18"
            r="15.9"
            fill="none"
            stroke="currentColor"
            strokeWidth="3"
            strokeLinecap="round"
            pathLength={100}
            strokeDasharray={`${left} 100`}
          />
        </svg>
        <Icon name="timer" className="size-4" />
      </span>
      <div className="flex flex-col">
        <span className={`text-label-sm uppercase ${classes.ink}`}>{t("timeRemaining")}</span>
        <span
          className={`font-headline text-timer leading-none tnum ${classes.ink}`}
          dir="ltr"
          data-tone={tone}
        >
          {formatClock(remainingMs)}
        </span>
      </div>
      <span className="sr-only" role="alert">
        {notice}
      </span>
    </div>
  );
}
