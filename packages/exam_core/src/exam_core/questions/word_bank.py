"""Complete the missing: the student places words from a bank into numbered blanks.

The text marks blanks as [1], [2], ... The bank holds the right words plus extra wrong
ones, so the last blank is never free. Scored per blank by default.
"""

import re
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from exam_core.enums import GradeStatus, IssueCode, QuestionType, WordBankScoring
from exam_core.questions.base import (
    AnswerBase,
    DraftBase,
    GradeResult,
    IdFactory,
    ItemId,
    KeyBase,
    NonBlankText,
    QuestionBase,
    Strict,
    make_result,
    unique_ids,
)
from exam_core.spreadsheet.rows import RowReader
from exam_core.spreadsheet.spec import (
    BOOL_CHOICES,
    BOOL_FALSE,
    BOOL_TRUE,
    Column,
    SheetSpec,
    leading_columns,
    trailing_columns,
)

MAX_BLANKS = 8
MAX_BANK_WORDS = 20
MARKER = re.compile(r"\[(\d{1,2})\]")
_WORD_SPLIT = re.compile(r"[;\n]+")

BlankNumber = Annotated[int, Field(ge=1, le=MAX_BLANKS)]


def blank_numbers(text: str) -> list[int]:
    """Marker numbers in the order they appear."""
    return [int(m) for m in MARKER.findall(text)]


def _check_markers(text: str) -> int:
    numbers = blank_numbers(text)
    if not numbers:
        raise ValueError("text has no blanks; mark them [1], [2], ...")
    if sorted(numbers) != list(range(1, len(numbers) + 1)):
        raise ValueError("blanks must be numbered [1], [2], ... each exactly once")
    if len(numbers) > MAX_BLANKS:
        raise ValueError(f"at most {MAX_BLANKS} blanks")
    return len(numbers)


class BankWord(Strict):
    id: ItemId
    text: NonBlankText


class WordBankQuestion(QuestionBase):
    type: Literal[QuestionType.WORD_BANK] = QuestionType.WORD_BANK
    bank: tuple[BankWord, ...] = Field(min_length=1, max_length=MAX_BANK_WORDS)
    allow_reuse: bool = False
    scoring: WordBankScoring = WordBankScoring.PER_BLANK

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        blanks = _check_markers(self.text)
        if len({w.id for w in self.bank}) != len(self.bank):
            raise ValueError("word IDs must be unique")
        if not self.allow_reuse and len(self.bank) < blanks:
            raise ValueError("the bank has fewer words than blanks")
        return self

    @property
    def blank_count(self) -> int:
        return len(blank_numbers(self.text))


class WordBankKey(KeyBase):
    type: Literal[QuestionType.WORD_BANK] = QuestionType.WORD_BANK
    blanks: dict[BlankNumber, ItemId] = Field(min_length=1)


class WordBankAnswer(AnswerBase):
    type: Literal[QuestionType.WORD_BANK] = QuestionType.WORD_BANK
    blanks: dict[BlankNumber, ItemId] = Field(default_factory=dict)


class WordBankDraft(DraftBase):
    type: Literal[QuestionType.WORD_BANK] = QuestionType.WORD_BANK
    blank_words: tuple[NonBlankText, ...] = Field(min_length=1, max_length=MAX_BLANKS)
    extra_words: tuple[NonBlankText, ...] = ()
    allow_reuse: bool = False
    scoring: WordBankScoring = WordBankScoring.PER_BLANK

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if _check_markers(self.text) != len(self.blank_words):
            raise ValueError("each blank needs exactly one word")
        folded = [w.casefold() for w in self.blank_words]
        if not self.allow_reuse and len(set(folded)) != len(folded):
            raise ValueError("the same word fills two blanks; allow reuse or change the words")
        if {w.casefold() for w in self.extra_words} & set(folded):
            raise ValueError("an extra word is also a right answer")
        if len(set(folded)) + len(self.extra_words) > MAX_BANK_WORDS:
            raise ValueError(f"the bank holds at most {MAX_BANK_WORDS} words")
        return self


def check_key(question: WordBankQuestion, key: WordBankKey) -> None:
    if set(key.blanks) != set(range(1, question.blank_count + 1)):
        raise ValueError("key must give one word for every blank")
    if not set(key.blanks.values()) <= {w.id for w in question.bank}:
        raise ValueError("key refers to words that are not in the bank")
    if not question.allow_reuse and len(set(key.blanks.values())) != len(key.blanks):
        raise ValueError("key reuses a word but reuse is not allowed")


def grade(
    question: WordBankQuestion, key: WordBankKey, answer: WordBankAnswer | None
) -> GradeResult:
    if answer is None or not answer.blanks:
        return make_result(question, GradeStatus.UNANSWERED)
    unknown_words = set(answer.blanks.values()) - {w.id for w in question.bank}
    unknown_blanks = set(answer.blanks) - set(key.blanks)
    if unknown_words or unknown_blanks:
        return make_result(
            question,
            GradeStatus.INVALID,
            unknown_word_ids=sorted(unknown_words),
            unknown_blanks=sorted(unknown_blanks),
        )
    right = sorted(n for n, word in key.blanks.items() if answer.blanks.get(n) == word)
    detail = {"right_blanks": right, "total_blanks": len(key.blanks)}
    if len(right) == len(key.blanks):
        return make_result(question, GradeStatus.CORRECT, Decimal(1), **detail)
    if right and question.scoring is WordBankScoring.PER_BLANK:
        return make_result(
            question, GradeStatus.PARTIAL, Decimal(len(right)) / len(key.blanks), **detail
        )
    return make_result(question, GradeStatus.INCORRECT, **detail)


# ---- spreadsheet ------------------------------------------------------------------------

COL_SENTENCE = "sentence"
COL_EXTRA = "extra_words"
COL_REUSE = "allow_reuse"
COL_SCORING = "scoring"
BLANK_COLUMNS = tuple(f"blank_{n}" for n in range(1, MAX_BLANKS + 1))

SHEET = SheetSpec(
    title="Word bank",
    columns=(
        *leading_columns(),
        Column(
            COL_SENTENCE,
            "Sentence",
            "Mark each blank as [1], [2], ... in order.",
            width=48,
            required=True,
        ),
        *(
            Column(col, f"Word for [{n}]", f"The word that fits blank [{n}].", 16, required=n == 1)
            for n, col in enumerate(BLANK_COLUMNS, start=1)
        ),
        Column(
            COL_EXTRA,
            "Extra wrong words",
            "Wrong words added to the bank, separated by ; (recommended).",
            width=30,
        ),
        Column(
            COL_REUSE,
            "Allow reuse",
            "TRUE if one word may fill several blanks. Default FALSE.",
            width=11,
            choices=BOOL_CHOICES,
        ),
        Column(
            COL_SCORING,
            "Scoring",
            "per_blank (default) or all_or_nothing.",
            width=15,
            choices=tuple(s.value for s in WordBankScoring),
        ),
        *trailing_columns(),
    ),
    example={
        "chapter": 1,
        "difficulty": "easy",
        "sentence": "A [1] repeats code, and a [2] stores a value.",
        "blank_1": "loop",
        "blank_2": "variable",
        "extra_words": "compiler; index",
        "allow_reuse": "FALSE",
        "scoring": "per_blank",
        "points": 2,
        "dir": "ltr",
    },
)


def parse_row(reader: RowReader) -> WordBankDraft | None:
    common = reader.common()
    text = reader.text(COL_SENTENCE, required=True)
    max_chars = reader.limits.option_max_chars
    words = [reader.text(col, max_chars=max_chars) for col in BLANK_COLUMNS]

    marker_count = 0
    if text is not None:
        try:
            marker_count = _check_markers(text)
        except ValueError as exc:
            reader.problem(COL_SENTENCE, IssueCode.INVALID_VALUE, str(exc))
    if marker_count:
        for n, (col, word) in enumerate(zip(BLANK_COLUMNS, words, strict=True), start=1):
            if n <= marker_count and word is None:
                reader.problem(col, IssueCode.REQUIRED, f"is required: the sentence has [{n}]")
            elif n > marker_count and word is not None:
                reader.problem(col, IssueCode.BAD_REFERENCE, f"the sentence has no [{n}]")

    allow_reuse = reader.boolean(COL_REUSE, default=False)
    scoring = reader.choice(COL_SCORING, WordBankScoring, default=WordBankScoring.PER_BLANK)
    blank_words = [w for w in words[:marker_count] if w is not None]
    folded_blanks = [w.casefold() for w in blank_words]
    if not allow_reuse and len(set(folded_blanks)) != len(folded_blanks):
        reader.problem(
            COL_REUSE,
            IssueCode.INVALID_VALUE,
            "the same word fills two blanks; set TRUE or change it",
        )

    extra_raw = reader.text(COL_EXTRA)
    extras: list[str] = []
    for part in _WORD_SPLIT.split(extra_raw or ""):
        word = part.strip()
        if not word:
            continue
        if len(word) > max_chars:
            reader.problem(COL_EXTRA, IssueCode.TEXT_TOO_LONG, f"{word[:20]!r}... is too long")
        elif word.casefold() in folded_blanks:
            reader.problem(COL_EXTRA, IssueCode.DUPLICATE, f"{word!r} is also a right answer")
        elif word.casefold() in {e.casefold() for e in extras}:
            reader.warn(COL_EXTRA, IssueCode.DUPLICATE, f"{word!r} is listed twice; kept once")
        else:
            extras.append(word)
    if not extras and reader.ok:
        reader.warn(
            COL_EXTRA, IssueCode.NO_EXTRA_WORDS, "no extra wrong words: the last blank will be free"
        )

    if not reader.ok:
        return None
    return WordBankDraft(
        **common,
        text=text,
        blank_words=tuple(blank_words),
        extra_words=tuple(extras),
        allow_reuse=allow_reuse,
        scoring=scoring,
    )


def materialize(
    draft: WordBankDraft,
    *,
    question_id: str,
    version: int,
    subject: str,
    image: str | None,
    new_id: IdFactory,
) -> tuple[WordBankQuestion, WordBankKey]:
    distinct: list[str] = []
    for word in draft.blank_words:
        if word.casefold() not in {d.casefold() for d in distinct}:
            distinct.append(word)
    all_words = distinct + list(draft.extra_words)
    ids = unique_ids(len(all_words), new_id)
    id_by_word = {w.casefold(): i for w, i in zip(all_words, ids, strict=True)}
    # Order by the random ID so the stored order says nothing about which words are right.
    bank = tuple(
        sorted(
            (BankWord(id=i, text=w) for w, i in zip(all_words, ids, strict=True)),
            key=lambda b: b.id,
        )
    )
    question = WordBankQuestion(
        **draft.common_fields(
            question_id=question_id, version=version, subject=subject, image=image
        ),
        bank=bank,
        allow_reuse=draft.allow_reuse,
        scoring=draft.scoring,
    )
    key = WordBankKey(
        question_id=question_id,
        version=version,
        blanks={n: id_by_word[w.casefold()] for n, w in enumerate(draft.blank_words, start=1)},
    )
    return question, key


def to_row(question: WordBankQuestion, key: WordBankKey) -> dict[str, Any]:
    text_by_id = {w.id: w.text for w in question.bank}
    row: dict[str, Any] = {COL_SENTENCE: question.text}
    for n, word_id in sorted(key.blanks.items()):
        row[BLANK_COLUMNS[n - 1]] = text_by_id[word_id]
    used = set(key.blanks.values())
    row[COL_EXTRA] = "; ".join(w.text for w in question.bank if w.id not in used)
    row[COL_REUSE] = BOOL_TRUE if question.allow_reuse else BOOL_FALSE
    row[COL_SCORING] = question.scoring.value
    return row
