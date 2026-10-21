// Review & finish: what is unanswered or flagged, and a final, explicit submit. A native modal
// <dialog> gives focus trapping and Escape for free.
import { useEffect, useRef } from "react";
import { useLang } from "../i18n";
import type { CellInfo } from "./Matrix";
import { Icon } from "./Icon";

export function ReviewDialog({
  open,
  cells,
  pending,
  submitting,
  failed,
  onJump,
  onClose,
  onSubmit,
}: {
  open: boolean;
  cells: CellInfo[];
  pending: number;
  submitting: boolean;
  failed: boolean;
  onJump: (index: number) => void;
  onClose: () => void;
  onSubmit: () => void;
}) {
  const { t } = useLang();
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  const unanswered = cells.flatMap((c, i) => (c.answered ? [] : [i]));
  const flagged = cells.flatMap((c, i) => (c.flagged ? [i] : []));
  const answered = cells.length - unanswered.length;

  function list(indexes: number[]) {
    if (indexes.length === 0)
      return <p className="text-body-sm text-on-surface-variant">{t("reviewNone")}</p>;
    return (
      <ul className="flex flex-wrap gap-xs">
        {indexes.map((i) => (
          <li key={i}>
            <button
              type="button"
              className="btn btn-sm btn-secondary tnum"
              onClick={() => {
                onJump(i);
                onClose();
              }}
            >
              {t("goTo", { n: i + 1 })}
            </button>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <dialog
      ref={ref}
      aria-labelledby="review-title"
      onClose={onClose}
      className="m-auto w-[min(40rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-lowest p-0 text-on-surface shadow-raised backdrop:bg-ink/40"
    >
      <div className="flex flex-col gap-lg p-lg">
        <h2 id="review-title" className="font-headline text-headline-md">
          {t("reviewTitle")}
        </h2>
        <p className="text-body-lg">{t("reviewSummary", { answered, total: cells.length })}</p>
        <section className="flex flex-col gap-xs">
          <h3 className="eyebrow">{t("reviewOpen")}</h3>
          {list(unanswered)}
        </section>
        <section className="flex flex-col gap-xs">
          <h3 className="eyebrow">{t("reviewFlagged")}</h3>
          {list(flagged)}
        </section>
        {pending > 0 && (
          <p className="alert alert-warn" role="alert">
            <Icon name="cloud_off" />
            {t("reviewPending", { count: pending })}
          </p>
        )}
        {failed && (
          <p className="alert alert-danger" role="alert">
            <Icon name="error" />
            {t("submitFailed")}
          </p>
        )}
        <p className="text-body-sm text-on-surface-variant">{t("reviewFinal")}</p>
        <div className="flex flex-wrap justify-end gap-sm">
          <button type="button" className="btn btn-secondary" onClick={onClose} autoFocus>
            {t("backToExam")}
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={pending > 0 || submitting}
            onClick={onSubmit}
          >
            <Icon name="task_alt" />
            {t(submitting ? "submitting" : "submit")}
          </button>
        </div>
      </div>
    </dialog>
  );
}
