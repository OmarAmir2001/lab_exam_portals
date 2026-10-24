import type { McqAnswer, McqQuestion } from "../api/types";
import { Icon } from "../components/Icon";
import { useLang } from "../i18n";
import { optionLetter } from "./letters";
import { QuestionImage } from "./QuestionImage";
import { isRtlText } from "./text";
import type { KindFor, QuestionViewProps } from "./types";

function McqView({ question, answer, onChange }: QuestionViewProps<McqQuestion, McqAnswer>) {
  const { t } = useLang();
  const multiple = question.selection === "multiple";
  const selected = new Set(answer?.selected_option_ids ?? []);
  const rtl = isRtlText(question);

  function choose(optionId: string, checked: boolean) {
    let next: string[];
    if (!multiple) next = [optionId];
    else if (checked)
      next = question.options
        .filter((o) => o.id === optionId || selected.has(o.id))
        .map((o) => o.id);
    else next = [...selected].filter((id) => id !== optionId);
    onChange({ type: "mcq", selected_option_ids: next });
  }

  return (
    <fieldset className="flex flex-col gap-sm">
      <legend className="mb-sm text-label-md text-on-surface-variant">
        {t(multiple ? "mcqHelpMulti" : "mcqHelpSingle")}
      </legend>
      {question.options.map((option, index) => {
        const checked = selected.has(option.id);
        const letter = optionLetter(index, rtl);
        return (
          <label
            key={option.id}
            className="option-card has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent"
          >
            <input
              type={multiple ? "checkbox" : "radio"}
              name={`q-${question.id}`}
              value={option.id}
              checked={checked}
              onChange={(event) => choose(option.id, event.target.checked)}
              className="sr-only"
            />
            <Icon
              name={
                multiple
                  ? checked
                    ? "check_box"
                    : "check_box_outline_blank"
                  : checked
                    ? "radio_button_checked"
                    : "radio_button_unchecked"
              }
              className={checked ? "text-accent" : "text-outline"}
            />
            <span className="flex size-7 shrink-0 items-center justify-center rounded-sm bg-surface-high font-mono text-label-md font-bold text-on-surface-variant">
              {letter}
            </span>
            <span className="flex min-w-0 flex-1 flex-col gap-sm" dir={question.dir ?? "auto"}>
              <span className="break-words">{option.text}</span>
              {option.image && (
                <QuestionImage sha256={option.image} alt={t("optionPicture", { letter })} />
              )}
            </span>
          </label>
        );
      })}
    </fieldset>
  );
}

export const mcq: KindFor<"mcq"> = {
  isAnswered: (_question, answer) => (answer?.selected_option_ids.length ?? 0) > 0,
  typeLabel: (question) => (question.selection === "multiple" ? "typeMcqMulti" : "typeMcq"),
  View: McqView,
};
