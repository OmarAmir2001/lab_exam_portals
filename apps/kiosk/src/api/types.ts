// Names for the generated portal contract (src/api/schema.d.ts comes from openapi.json, which a
// Python test keeps equal to the master's API).
import type { components } from "./schema";

type S = components["schemas"];

export type PortalStatus = S["PortalStatus"];
export type PortalState = PortalStatus["state"];
export type TimeView = S["TimeView"];
export type AnswerSaved = S["AnswerSaved"];

export type McqQuestion = S["McqQuestion"];
export type TrueFalseQuestion = S["TrueFalseQuestion"];
export type WordBankQuestion = S["WordBankQuestion"];
export type Question = McqQuestion | TrueFalseQuestion | WordBankQuestion;
export type QuestionType = Question["type"];

export type McqAnswer = Required<S["McqAnswer"]>;
export type TrueFalseAnswer = Required<S["TrueFalseAnswer"]>;
export type WordBankAnswer = Required<S["WordBankAnswer"]>;
export type Answer = McqAnswer | TrueFalseAnswer | WordBankAnswer;

export type PaperView = Omit<S["PaperView"], "answers"> & {
  answers: Record<string, { answer: Answer; seq: number }>;
};
