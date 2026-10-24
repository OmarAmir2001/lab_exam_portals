// The next two questions, read-only, so the student sees what is coming (as in the design).
import type { Question } from "../api/types";
import { useLang } from "../i18n";
import { kindOf } from "../questions/registry";
import { questionDir } from "../questions/text";
import { Icon } from "./Icon";
import type { CellInfo } from "./Matrix";

export function Previews({
  cells,
  current,
  onJump,
}: {
  cells: CellInfo[];
  current: number;
  onJump: (index: number) => void;
}) {
  const { t } = useLang();
  const upcoming = cells.map((cell, index) => ({ ...cell, index })).slice(current + 1, current + 3);
  if (upcoming.length === 0) return null;
  return (
    <div className="grid grid-cols-1 gap-md md:grid-cols-2">
      {upcoming.map(({ question, answered, flagged, index }) => (
        <article key={question.id} className="card flex flex-col justify-between gap-md">
          <div className="flex flex-col gap-xs">
            <div className="flex items-center justify-between gap-sm">
              <span className="rounded-xs bg-surface-high px-xs py-0.5 font-label text-label-sm text-on-surface-variant">
                {t("upNext", { n: index + 1 })} · {t(kindOf(question).typeLabel(question))}
              </span>
              {flagged && <Icon name="flag" className="text-warn" />}
              {!flagged && answered && <Icon name="check_circle" className="text-ok" />}
            </div>
            <p
              className="line-clamp-3 text-body-md text-on-surface-variant"
              dir={questionDir(question)}
            >
              {previewText(question)}
            </p>
          </div>
          <div className="flex items-center justify-between text-label-md">
            <span className={answered ? "font-semibold text-ok" : "text-outline"}>
              {t(answered ? "answered" : "notAnswered")}
            </span>
            <button
              type="button"
              className="btn-link inline-flex items-center gap-xs"
              onClick={() => onJump(index)}
            >
              {t("jumpTo", { n: index + 1 })}
              <Icon name="arrow_forward" directional />
            </button>
          </div>
        </article>
      ))}
    </div>
  );
}

function previewText(question: Question): string {
  return question.type === "word_bank"
    ? question.text.replace(/\[(\d{1,2})\]/g, "[ $1 ]")
    : question.text;
}
