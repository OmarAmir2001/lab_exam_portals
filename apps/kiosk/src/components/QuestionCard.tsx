// The active question: header (number, type, chapter, points), its text and picture, and the
// type's own answer view from the registry.
import type { Answer, Question } from "../api/types";
import { useLang } from "../i18n";
import { QuestionImage } from "../questions/QuestionImage";
import { kindOf } from "../questions/registry";
import { questionDir } from "../questions/text";

export function QuestionCard({
  question,
  number,
  answer,
  onChange,
}: {
  question: Question;
  number: number;
  answer: Answer | undefined;
  onChange: (answer: Answer) => void;
}) {
  const { t } = useLang();
  const kind = kindOf(question);
  const View = kind.View;
  const headingId = `q-${question.id}-heading`;
  return (
    <section aria-labelledby={headingId} className="card flex flex-col gap-lg overflow-hidden p-0">
      <header className="flex flex-wrap items-center justify-between gap-sm bg-surface-low px-lg py-md">
        <div className="flex items-center gap-sm">
          <h2
            id={headingId}
            className="rounded-sm bg-primary px-sm py-1 font-headline text-headline-sm text-on-primary tnum"
          >
            {t("questionBadge", { n: String(number).padStart(2, "0") })}
          </h2>
          <span className="font-headline text-headline-sm text-on-surface">
            {t(kind.typeLabel(question))}
          </span>
        </div>
        <div className="flex items-center gap-sm text-label-md">
          <span className="rounded-full bg-surface-high px-sm py-0.5 text-on-surface-variant">
            {t("chapter", { chapter: question.chapter })}
          </span>
          <span className="rounded-full bg-tertiary-fixed px-sm py-0.5 font-semibold text-on-tertiary-fixed tnum">
            {question.points === 1 ? t("point") : t("points", { points: question.points })}
          </span>
        </div>
      </header>
      <div className="flex flex-col gap-lg px-lg pb-lg">
        {question.type !== "word_bank" && (
          <p
            className="text-body-lg whitespace-pre-line text-on-surface"
            dir={questionDir(question)}
          >
            {question.text}
          </p>
        )}
        {question.image && <QuestionImage sha256={question.image} alt={t("picture")} />}
        <View key={question.id} question={question} answer={answer} onChange={onChange} />
      </div>
    </section>
  );
}
