const LATIN = ["A", "B", "C", "D", "E", "F"];
const ARABIC = ["أ", "ب", "ج", "د", "هـ", "و"];

/** Option letters follow the question's own direction, not the interface language. */
export function optionLetter(index: number, rtl: boolean): string {
  return (rtl ? ARABIC : LATIN)[index] ?? String(index + 1);
}
