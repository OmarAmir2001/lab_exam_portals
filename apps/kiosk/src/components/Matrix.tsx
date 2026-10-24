// The left column: the question matrix (jump anywhere), chapter progress, and this seat's link.
import type { PortalStatus, Question } from "../api/types";
import { useLang } from "../i18n";
import type { QueueSnapshot } from "../state/answerQueue";
import { Icon } from "./Icon";
import { LanguageToggle } from "./TopBar";

export interface CellInfo {
  question: Question;
  answered: boolean;
  flagged: boolean;
}

const pad = (n: number) => String(n).padStart(2, "0");

export function progressClass(done: number, total: number): string {
  const tens = total > 0 ? Math.floor((done / total) * 10) * 10 : 0;
  return `progress-${tens}`;
}

export function Matrix({
  cells,
  current,
  onJump,
}: {
  cells: CellInfo[];
  current: number;
  onJump: (index: number) => void;
}) {
  const { t } = useLang();
  const answered = cells.filter((c) => c.answered).length;
  const flagged = cells.filter((c) => c.flagged).length;
  const chapters = new Map<number, { total: number; done: number }>();
  for (const cell of cells) {
    const entry = chapters.get(cell.question.chapter) ?? { total: 0, done: 0 };
    entry.total += 1;
    entry.done += cell.answered ? 1 : 0;
    chapters.set(cell.question.chapter, entry);
  }

  return (
    <nav aria-label={t("matrix")} className="card flex flex-col gap-md p-md">
      <div className="flex items-start justify-between gap-sm">
        <div className="flex flex-col">
          <h2 className="font-headline text-headline-sm">{t("matrix")}</h2>
          <span className="text-label-md text-on-surface-variant">
            {t("progress", { answered, total: cells.length })}
          </span>
        </div>
        <LanguageToggle />
      </div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-surface-high" aria-hidden="true">
        <div
          className={`h-full rounded-full bg-secondary transition-all ${progressClass(answered, cells.length)}`}
        />
      </div>
      <ul className="grid grid-cols-2 gap-xs rounded-md bg-surface-low px-sm py-xs text-label-md text-on-surface-variant">
        <li className="flex items-center gap-xs">
          <Icon name="check_circle" className="text-ok" />
          {t("legendAnswered", { count: answered })}
        </li>
        <li className="flex items-center gap-xs font-semibold text-on-surface">
          <span className="size-3 rounded-xs bg-primary-container" aria-hidden="true" />
          {t("legendCurrent")}
        </li>
        <li className="flex items-center gap-xs">
          <Icon name="flag" className="text-warn" />
          {t("legendFlagged", { count: flagged })}
        </li>
        <li className="flex items-center gap-xs">
          <span className="size-3 rounded-xs border border-ink-subtle" aria-hidden="true" />
          {t("legendOpen", { count: cells.length - answered })}
        </li>
      </ul>
      <ol className="grid grid-cols-5 gap-xs">
        {cells.map((cell, index) => {
          const state = cell.flagged ? "flagged" : cell.answered ? "answered" : "unvisited";
          const words = [
            t("goTo", { n: index + 1 }),
            t(cell.answered ? "cellAnswered" : "cellOpen"),
            ...(cell.flagged ? [t("cellFlagged")] : []),
          ];
          return (
            <li key={cell.question.id}>
              <button
                type="button"
                className="q-cell w-full cursor-pointer"
                data-state={state}
                aria-current={index === current ? "true" : undefined}
                aria-label={words.join(", ")}
                onClick={() => onJump(index)}
              >
                {pad(index + 1)}
                {cell.answered && (
                  <Icon name="check_circle" className="absolute end-0.5 top-0.5 size-3" />
                )}
                {cell.flagged && <Icon name="flag" className="absolute start-0.5 top-0.5 size-3" />}
              </button>
            </li>
          );
        })}
      </ol>
      <ul className="flex flex-col gap-xs text-label-md text-on-surface-variant">
        {[...chapters]
          .sort(([a], [b]) => a - b)
          .map(([chapter, { total, done }]) => (
            <li key={chapter} className="flex items-center justify-between">
              <span>{t("chapterLine", { chapter })}</span>
              <span className={done === total ? "font-semibold text-ok tnum" : "tnum"}>
                {t("chapterProgress", { answered: done, total })}
              </span>
            </li>
          ))}
      </ul>
    </nav>
  );
}

export function SeatCard({
  status,
  online,
  save,
}: {
  status: PortalStatus;
  online: boolean;
  save: QueueSnapshot;
}) {
  const { t } = useLang();
  const rows: [string, string, string][] = [
    [
      t("connMaster"),
      t(online ? "connOk" : "connLost"),
      online ? "font-semibold text-ok" : "font-semibold text-danger",
    ],
    [
      t("connSaving"),
      save.pending ? t("connPending", { count: save.pending }) : t("connAllSaved"),
      save.pending ? "font-semibold text-warn" : "font-semibold text-ok",
    ],
    [t("connSeat"), `${status.seat} · ${status.lab_id}`, "font-mono text-on-surface"],
    [t("connPc"), status.pc_address, "font-mono text-on-surface"],
  ];
  return (
    <section className="panel-low flex flex-col gap-xs p-md">
      <h2 className="eyebrow">{t("connection")}</h2>
      <dl className="flex flex-col gap-1 text-label-md">
        {rows.map(([label, value, tone]) => (
          <div key={label} className="flex items-center justify-between gap-sm">
            <dt className="text-on-surface-variant">{label}</dt>
            <dd className={tone}>
              <bdi>{value}</bdi>
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
