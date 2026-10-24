// The question-type registry's contract. Adding a type means one module that provides these
// (plus its model and grader in exam_core and its sheet in the template).
import type { ComponentType } from "react";
import type { Answer, Question, QuestionType } from "../api/types";
import type { StringKey } from "../i18n";

export interface QuestionViewProps<Q extends Question, A extends Answer> {
  question: Q;
  answer: A | undefined;
  onChange: (answer: A) => void;
}

export interface QuestionKind<Q extends Question, A extends Answer> {
  /** Counts as answered in the matrix and the review (a half-filled word bank does not). */
  isAnswered: (question: Q, answer: A | undefined) => boolean;
  typeLabel: (question: Q) => StringKey;
  View: ComponentType<QuestionViewProps<Q, A>>;
}

export type KindFor<T extends QuestionType> = QuestionKind<
  Extract<Question, { type: T }>,
  Extract<Answer, { type: T }>
>;
