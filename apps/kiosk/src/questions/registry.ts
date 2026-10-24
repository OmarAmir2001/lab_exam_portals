import type { Answer, Question, QuestionType } from "../api/types";
import { mcq } from "./mcq";
import { trueFalse } from "./trueFalse";
import { wordBank } from "./wordBank";
import type { KindFor, QuestionKind } from "./types";

const KINDS: { [T in QuestionType]: KindFor<T> } = {
  mcq,
  true_false: trueFalse,
  word_bank: wordBank,
};

/** The registry entry for a question (types are matched by the `type` discriminator). */
export function kindOf(question: Question): QuestionKind<Question, Answer> {
  return KINDS[question.type] as unknown as QuestionKind<Question, Answer>;
}

export function isAnswered(question: Question, answer: Answer | undefined): boolean {
  return (
    answer !== undefined &&
    answer.type === question.type &&
    kindOf(question).isAnswered(question, answer)
  );
}
