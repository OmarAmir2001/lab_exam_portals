import type { TrueFalseAnswer, TrueFalseQuestion } from "../api/types";
import { Icon } from "../components/Icon";
import { useLang } from "../i18n";
import type { KindFor, QuestionViewProps } from "./types";

function TrueFalseView({
  question,
  answer,
  onChange,
}: QuestionViewProps<TrueFalseQuestion, TrueFalseAnswer>) {
  const { t } = useLang();
  const value = answer?.value ?? null;
  return (
    <fieldset>
      <legend className="mb-sm text-label-md text-on-surface-variant">{t("tfHelp")}</legend>
      <div className="grid grid-cols-2 gap-sm">
        {([true, false] as const).map((choice) => {
          const checked = value === choice;
          return (
            <label
              key={String(choice)}
              className="tf-card has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent"
            >
              <input
                type="radio"
                name={`q-${question.id}`}
                checked={checked}
                onChange={() => onChange({ type: "true_false", value: choice })}
                className="sr-only"
              />
              <Icon
                name={checked ? "radio_button_checked" : "radio_button_unchecked"}
                className={checked ? "text-accent" : "text-outline"}
              />
              {t(choice ? "true" : "false")}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

export const trueFalse: KindFor<"true_false"> = {
  isAnswered: (_question, answer) => answer?.value === true || answer?.value === false,
  typeLabel: () => "typeTrueFalse",
  View: TrueFalseView,
};
