// Click-to-fill (no drag and drop: it is slow, error-prone and not keyboard friendly). Choose a
// blank, then a word; choosing a word with no blank selected fills the first empty one. Every
// control is a button, so Tab + Enter/Space does everything a mouse does.
import { useState } from "react";
import type { WordBankAnswer, WordBankQuestion } from "../api/types";
import { Icon } from "../components/Icon";
import { useLang } from "../i18n";
import { blankNumbers, wordBankSegments } from "./text";
import type { KindFor, QuestionViewProps } from "./types";

function WordBankView({
  question,
  answer,
  onChange,
}: QuestionViewProps<WordBankQuestion, WordBankAnswer>) {
  const { t } = useLang();
  const blanks = answer?.blanks ?? {};
  const numbers = blankNumbers(question.text);
  const words = new Map(question.bank.map((w) => [w.id, w.text]));
  const used = new Set(Object.values(blanks));
  const firstEmpty = numbers.find((n) => !blanks[String(n)]) ?? null;
  const [chosen, setChosen] = useState<number | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const active = chosen !== null && !blanks[String(chosen)] ? chosen : firstEmpty;
  const filled = numbers.filter((n) => blanks[String(n)]).length;

  function save(next: Record<string, string>) {
    onChange({ type: "word_bank", blanks: next });
  }

  function pressBlank(number: number) {
    const key = String(number);
    if (blanks[key]) {
      const { [key]: _removed, ...rest } = blanks;
      save(rest);
      setChosen(number);
      setAnnouncement(t("cleared", { n: number }));
    } else {
      setChosen(number);
    }
  }

  function pressWord(wordId: string) {
    if (active === null) return;
    const next = { ...blanks, [String(active)]: wordId };
    save(next);
    setAnnouncement(t("placed", { word: words.get(wordId) ?? "", n: active }));
    setChosen(numbers.find((n) => n !== active && !next[String(n)]) ?? null);
  }

  return (
    <div className="flex flex-col gap-lg">
      <p className="text-label-md text-on-surface-variant">{t("wbHelp")}</p>

      <div className="flex flex-col gap-md rounded-lg bg-surface-low p-lg shadow-inner">
        <p className="text-body-lg leading-[2.6]" dir={question.dir ?? "auto"}>
          {wordBankSegments(question.text).map((piece, i) => {
            if (piece.kind === "text") return <span key={i}>{piece.text}</span>;
            const word = blanks[String(piece.number)];
            const isActive = !word && piece.number === active;
            return (
              <button
                key={i}
                type="button"
                className={`blank ${word ? "blank-filled" : "blank-empty"} ${isActive ? "blank-active" : ""} cursor-pointer`}
                aria-pressed={isActive}
                aria-label={
                  word
                    ? t("blankFilled", { n: piece.number, word: words.get(word) ?? "" })
                    : t("blankEmpty", { n: piece.number })
                }
                onClick={() => pressBlank(piece.number)}
              >
                <span className="text-label-sm font-normal text-outline">[{piece.number}]</span>
                {word ? (
                  <>
                    <bdi>{words.get(word)}</bdi>
                    <Icon name="close" className="opacity-60" />
                  </>
                ) : (
                  <>
                    <span>{t("fillHere")}</span>
                    <Icon name="add_circle" className="text-primary" />
                  </>
                )}
              </button>
            );
          })}
        </p>
        <div className="flex flex-wrap items-center justify-between gap-sm text-label-md text-on-surface-variant">
          <span className="inline-flex items-center gap-xs">
            <Icon name="info" className="text-secondary" />
            {t("blanksFilled", { filled, total: numbers.length })}
          </span>
          <button
            type="button"
            className="btn-link inline-flex items-center gap-xs text-danger"
            disabled={filled === 0}
            onClick={() => {
              save({});
              setChosen(null);
            }}
          >
            <Icon name="restart_alt" />
            {t("clearBlanks")}
          </button>
        </div>
      </div>

      <div className="flex flex-col gap-sm">
        <div className="flex flex-wrap items-center justify-between gap-sm">
          <h3 className="inline-flex items-center gap-xs font-headline text-headline-sm">
            <Icon name="token" className="text-primary" />
            {t("bankTitle")}
          </h3>
          <span className="text-label-md text-outline">{t("bankHelp")}</span>
        </div>
        <ul
          className="flex flex-wrap gap-sm rounded-lg bg-surface-container p-md"
          dir={question.dir ?? "auto"}
        >
          {question.bank.map((word) => {
            const taken = !question.allow_reuse && used.has(word.id);
            return (
              <li key={word.id}>
                <button
                  type="button"
                  className={`word-chip ${taken ? "word-chip-used" : ""}`}
                  disabled={taken || active === null}
                  aria-label={taken ? t("wordUsed", { word: word.text }) : word.text}
                  onClick={() => pressWord(word.id)}
                >
                  <Icon name={taken ? "lock" : "add"} />
                  <bdi>{word.text}</bdi>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
      <p className="sr-only" aria-live="polite">
        {announcement}
      </p>
    </div>
  );
}

export const wordBank: KindFor<"word_bank"> = {
  isAnswered: (question, answer) =>
    blankNumbers(question.text).every((n) => Boolean(answer?.blanks[String(n)])),
  typeLabel: () => "typeWordBank",
  View: WordBankView,
};
