// Every screen that is not the exam itself: waiting, wrong seat, offline, done, time up.
import type { ReactNode } from "react";
import type { PortalStatus } from "../api/types";
import { useLang } from "../i18n";
import { Icon } from "./Icon";
import { LanguageToggle } from "./TopBar";

type Tone = "info" | "ok" | "warn" | "danger";

const TONES: Record<Tone, string> = {
  info: "bg-primary-fixed text-on-primary-fixed",
  ok: "bg-ok-bg text-ok",
  warn: "bg-warn-bg text-warn",
  danger: "bg-danger-bg text-danger",
};

export function StateScreen({
  icon,
  tone = "info",
  title,
  children,
  status,
  action,
}: {
  icon: string;
  tone?: Tone;
  title: string;
  children: ReactNode;
  status?: PortalStatus | null;
  action?: ReactNode;
}) {
  const { t } = useLang();
  return (
    <main className="flex flex-1 items-center justify-center px-gutter py-xl">
      <section
        aria-labelledby="screen-title"
        className="card flex w-full max-w-panel flex-col gap-lg p-xl"
      >
        <div className="flex items-start justify-between gap-md">
          <span className={`flex size-14 items-center justify-center rounded-full ${TONES[tone]}`}>
            <Icon name={icon} className="size-7" />
          </span>
          <LanguageToggle />
        </div>
        <div className="flex flex-col gap-sm">
          <h1 id="screen-title" className="font-headline text-headline-lg">
            <bdi>{title}</bdi>
          </h1>
          <div className="flex flex-col gap-sm text-body-lg text-on-surface-variant">
            {children}
          </div>
        </div>
        {action}
        {status && (
          <dl className="grid grid-cols-3 gap-sm rounded-md bg-surface-low p-md text-label-md">
            <div>
              <dt className="eyebrow">{t("connSeat")}</dt>
              <dd className="font-mono text-headline-sm tnum">{status.seat}</dd>
            </div>
            <div>
              <dt className="eyebrow">{t("connLab")}</dt>
              <dd className="font-mono">
                <bdi>{status.lab_id}</bdi>
              </dd>
            </div>
            <div>
              <dt className="eyebrow">{t("connPc")}</dt>
              <dd className="font-mono">
                <bdi>{status.pc_address}</bdi>
              </dd>
            </div>
          </dl>
        )}
      </section>
    </main>
  );
}
