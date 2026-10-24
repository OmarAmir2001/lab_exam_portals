import type { Question } from "../api/types";

/** The HTML dir for a question's own text ("auto" lets the browser look at the first letter). */
export function questionDir(question: Question): "ltr" | "rtl" | "auto" {
  return question.dir ?? "auto";
}

export function isRtlText(question: Question): boolean {
  if (question.dir === "rtl") return true;
  if (question.dir === "ltr") return false;
  return /^[^A-Za-z]*[؀-ۿ]/.test(question.text);
}

export type Segment = { kind: "text"; text: string } | { kind: "blank"; number: number };

const MARKER = /\[(\d{1,2})\]/g; // same as exam_core.questions.word_bank.MARKER

/** "The CPU issues a [1] address" -> text and blank pieces, in reading order. */
export function wordBankSegments(text: string): Segment[] {
  const pieces: Segment[] = [];
  let position = 0;
  for (const match of text.matchAll(MARKER)) {
    const at = match.index ?? 0;
    if (at > position) pieces.push({ kind: "text", text: text.slice(position, at) });
    pieces.push({ kind: "blank", number: Number(match[1]) });
    position = at + match[0].length;
  }
  if (position < text.length) pieces.push({ kind: "text", text: text.slice(position) });
  return pieces;
}

export function blankNumbers(text: string): number[] {
  return wordBankSegments(text).flatMap((s) => (s.kind === "blank" ? [s.number] : []));
}
