import { clockTime, useLang } from "../i18n";
import type { QueueSnapshot } from "../state/answerQueue";
import { Icon } from "./Icon";

export function ControlBar({
  number,
  total,
  flagged,
  save,
  onFlag,
  onPrevious,
  onNext,
  onFinish,
}: {
  number: number;
  total: number;
  flagged: boolean;
  save: QueueSnapshot;
  onFlag: () => void;
  onPrevious: () => void;
  onNext: () => void;
  onFinish: () => void;
}) {
  const { t, lang } = useLang();
  return (
    <footer className="sticky bottom-0 z-30 border-t border-border bg-surface-lowest/95 px-gutter py-sm shadow-bar backdrop-blur">
      <div className="mx-auto flex max-w-[1720px] flex-wrap items-center justify-between gap-md">
        <div className="flex items-center gap-sm">
          <button
            type="button"
            className={
              flagged ? "btn border border-warn-border bg-warn-bg text-warn" : "btn btn-secondary"
            }
            aria-pressed={flagged}
            onClick={onFlag}
          >
            <Icon name="flag" className={flagged ? "text-warn" : "text-outline"} />
            {t(flagged ? "unflag" : "flag", { n: number })}
          </button>
          {save.lastSavedAt && (
            <span className="hidden text-label-md text-on-surface-variant tnum sm:inline">
              {t("savedAt", {
                time: clockTime(save.lastSavedAt, lang),
              })}
            </span>
          )}
        </div>
        <div className="flex items-center gap-sm">
          <button
            type="button"
            className="btn btn-secondary"
            disabled={number <= 1}
            onClick={onPrevious}
          >
            <Icon name="arrow_back" directional />
            {t("previous")}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={number >= total}
            onClick={onNext}
          >
            {t("next")}
            <Icon name="arrow_forward" directional />
          </button>
          <span className="mx-xs h-6 w-px bg-border" aria-hidden="true" />
          <button type="button" className="btn btn-danger font-bold" onClick={onFinish}>
            <Icon name="assignment_turned_in" />
            {t("finish")}
          </button>
        </div>
      </div>
    </footer>
  );
}
