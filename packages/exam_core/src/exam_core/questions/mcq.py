"""Multiple choice: single or multiple correct answers, options A-F in the template."""

import re
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from exam_core.enums import GradeStatus, IssueCode, McqScoring, McqSelection, QuestionType
from exam_core.questions.base import (
    AnswerBase,
    DraftBase,
    GradeResult,
    IdFactory,
    ImageRef,
    ItemId,
    KeyBase,
    NonBlankText,
    QuestionBase,
    Strict,
    make_result,
    unique_ids,
)
from exam_core.spreadsheet.rows import RowReader
from exam_core.spreadsheet.spec import Column, SheetSpec, leading_columns, trailing_columns

MAX_OPTIONS = 6
MIN_OPTIONS = 2
OPTION_LETTERS = "ABCDEF"
_LETTER_SPLIT = re.compile(r"[\s,;،]+")


class McqOption(Strict):
    id: ItemId
    text: NonBlankText
    image: ImageRef | None = None


class McqQuestion(QuestionBase):
    type: Literal[QuestionType.MCQ] = QuestionType.MCQ
    options: tuple[McqOption, ...] = Field(min_length=MIN_OPTIONS, max_length=MAX_OPTIONS)
    selection: McqSelection = McqSelection.SINGLE
    scoring: McqScoring = McqScoring.ALL_OR_NOTHING

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len({o.id for o in self.options}) != len(self.options):
            raise ValueError("option IDs must be unique")
        if self.selection is McqSelection.SINGLE and self.scoring is McqScoring.PER_ITEM:
            raise ValueError("per_item scoring needs multiple selection")
        return self


class McqKey(KeyBase):
    type: Literal[QuestionType.MCQ] = QuestionType.MCQ
    correct_option_ids: tuple[ItemId, ...] = Field(min_length=1, max_length=MAX_OPTIONS)


class McqAnswer(AnswerBase):
    type: Literal[QuestionType.MCQ] = QuestionType.MCQ
    selected_option_ids: tuple[ItemId, ...] = Field(default=(), max_length=MAX_OPTIONS)

    @model_validator(mode="after")
    def _no_duplicates(self) -> Self:
        if len(set(self.selected_option_ids)) != len(self.selected_option_ids):
            raise ValueError("an option is selected twice")
        return self


class McqDraft(DraftBase):
    type: Literal[QuestionType.MCQ] = QuestionType.MCQ
    options: tuple[NonBlankText, ...] = Field(min_length=MIN_OPTIONS, max_length=MAX_OPTIONS)
    correct: tuple[int, ...] = Field(min_length=1, max_length=MAX_OPTIONS)  # indexes into options
    selection: McqSelection = McqSelection.SINGLE
    scoring: McqScoring = McqScoring.ALL_OR_NOTHING

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if any(not 0 <= i < len(self.options) for i in self.correct):
            raise ValueError("correct answer refers to a missing option")
        if self.selection is McqSelection.SINGLE and len(self.correct) != 1:
            raise ValueError("single selection needs exactly one correct option")
        return self


def check_key(question: McqQuestion, key: McqKey) -> None:
    option_ids = {o.id for o in question.options}
    if not set(key.correct_option_ids) <= option_ids:
        raise ValueError("key refers to options the question does not have")
    if len(set(key.correct_option_ids)) != len(key.correct_option_ids):
        raise ValueError("key lists an option twice")
    if question.selection is McqSelection.SINGLE and len(key.correct_option_ids) != 1:
        raise ValueError("single selection needs exactly one correct option")


def grade(question: McqQuestion, key: McqKey, answer: McqAnswer | None) -> GradeResult:
    """All-or-nothing: the selected set must equal the correct set.

    Per-item (multiple selection only): (correct picks - wrong picks) / number correct,
    floored at 0, so ticking every box never earns full marks (and earns nothing once
    wrong options are at least as many as right ones).
    """
    if answer is None or not answer.selected_option_ids:
        return make_result(question, GradeStatus.UNANSWERED)
    selected = set(answer.selected_option_ids)
    unknown = selected - {o.id for o in question.options}
    if unknown:
        return make_result(question, GradeStatus.INVALID, unknown_option_ids=sorted(unknown))
    if question.selection is McqSelection.SINGLE and len(selected) > 1:
        return make_result(question, GradeStatus.INVALID, reason="several options on single choice")

    correct = set(key.correct_option_ids)
    detail = {"selected": sorted(selected), "correct": sorted(correct)}
    if selected == correct:
        return make_result(question, GradeStatus.CORRECT, Decimal(1), **detail)
    if question.scoring is McqScoring.PER_ITEM:
        net = len(selected & correct) - len(selected - correct)
        if net > 0:
            return make_result(question, GradeStatus.PARTIAL, Decimal(net) / len(correct), **detail)
    return make_result(question, GradeStatus.INCORRECT, **detail)


# ---- spreadsheet ------------------------------------------------------------------------

COL_QUESTION = "question"
COL_CORRECT = "correct"
COL_SELECTION = "selection"
COL_SCORING = "scoring"
OPTION_COLUMNS = tuple(f"option_{letter.lower()}" for letter in OPTION_LETTERS)

SHEET = SheetSpec(
    title="MCQ",
    columns=(
        *leading_columns(),
        Column(COL_QUESTION, "Question", "The question text.", width=48, required=True),
        *(
            Column(
                col,
                f"Option {letter}",
                "Leave later options empty if unused.",
                width=22,
                required=letter in "AB",
            )
            for col, letter in zip(OPTION_COLUMNS, OPTION_LETTERS, strict=True)
        ),
        Column(
            COL_CORRECT,
            "Correct",
            "Letter of the correct option. For several, type them like A,C.",
            width=10,
            required=True,
            choices=tuple(OPTION_LETTERS),
            strict_choices=False,
        ),
        Column(
            COL_SELECTION,
            "Selection",
            "single: one answer. multiple: the student may tick several. Default single.",
            width=11,
            choices=tuple(s.value for s in McqSelection),
        ),
        Column(
            COL_SCORING,
            "Scoring",
            "all_or_nothing (default) or per_item (multiple selection only).",
            width=15,
            choices=tuple(s.value for s in McqScoring),
        ),
        *trailing_columns(),
    ),
    example={
        "chapter": 2,
        "difficulty": "easy",
        "question": "Which keyword defines a function in Python?",
        "option_a": "def",
        "option_b": "func",
        "option_c": "function",
        "option_d": "lambda",
        "correct": "A",
        "selection": "single",
        "points": 1,
        "dir": "ltr",
    },
)


def parse_row(reader: RowReader) -> McqDraft | None:
    common = reader.common()
    text = reader.text(COL_QUESTION, required=True)
    raw_options = [
        reader.text(col, max_chars=reader.limits.option_max_chars) for col in OPTION_COLUMNS
    ]
    last_filled = max((i for i, o in enumerate(raw_options) if o is not None), default=-1)
    for i in range(last_filled):
        if raw_options[i] is None:
            reader.problem(
                OPTION_COLUMNS[i], IssueCode.REQUIRED, "is empty but a later option is filled"
            )
    options = [o for o in raw_options[: last_filled + 1] if o is not None]
    if len(options) < MIN_OPTIONS:
        reader.problem(OPTION_COLUMNS[1], IssueCode.REQUIRED, "at least two options are needed")
    seen: dict[str, int] = {}
    for i, option in enumerate(raw_options):
        if option is None:
            continue
        folded = option.casefold()
        if folded in seen:
            reader.problem(
                OPTION_COLUMNS[i],
                IssueCode.DUPLICATE,
                f"repeats option {OPTION_LETTERS[seen[folded]]}",
            )
        seen.setdefault(folded, i)

    selection = reader.choice(COL_SELECTION, McqSelection, default=McqSelection.SINGLE)
    scoring = reader.choice(COL_SCORING, McqScoring, default=McqScoring.ALL_OR_NOTHING)
    correct = _parse_correct(reader, last_filled + 1)
    if selection is McqSelection.SINGLE and correct is not None and len(correct) != 1:
        reader.problem(
            COL_CORRECT,
            IssueCode.INVALID_VALUE,
            "has several letters; set Selection to multiple or keep one letter",
        )
    if selection is McqSelection.SINGLE and scoring is McqScoring.PER_ITEM:
        reader.problem(COL_SCORING, IssueCode.INVALID_VALUE, "per_item needs Selection = multiple")

    if not reader.ok:
        return None
    return McqDraft(
        **common,
        text=text,
        options=tuple(options),
        correct=tuple(correct or ()),
        selection=selection,
        scoring=scoring,
    )


def _parse_correct(reader: RowReader, option_count: int) -> list[int] | None:
    raw = reader.text(COL_CORRECT, required=True, max_chars=32)
    if raw is None:
        return None
    letters = [part.upper() for part in _LETTER_SPLIT.split(raw) if part]
    indexes: list[int] = []
    for letter in letters:
        if len(letter) != 1 or letter not in OPTION_LETTERS:
            reader.problem(COL_CORRECT, IssueCode.INVALID_VALUE, f"{letter!r} is not a letter A-F")
            return None
        index = OPTION_LETTERS.index(letter)
        if index >= option_count:
            reader.problem(COL_CORRECT, IssueCode.BAD_REFERENCE, f"option {letter} is empty")
            return None
        if index in indexes:
            reader.problem(COL_CORRECT, IssueCode.DUPLICATE, f"{letter} is listed twice")
            return None
        indexes.append(index)
    if not indexes:
        reader.problem(COL_CORRECT, IssueCode.REQUIRED, "is required")
        return None
    return sorted(indexes)


def materialize(
    draft: McqDraft,
    *,
    question_id: str,
    version: int,
    subject: str,
    image: str | None,
    new_id: IdFactory,
) -> tuple[McqQuestion, McqKey]:
    ids = unique_ids(len(draft.options), new_id)
    question = McqQuestion(
        **draft.common_fields(
            question_id=question_id, version=version, subject=subject, image=image
        ),
        options=tuple(McqOption(id=i, text=t) for i, t in zip(ids, draft.options, strict=True)),
        selection=draft.selection,
        scoring=draft.scoring,
    )
    key = McqKey(
        question_id=question_id,
        version=version,
        correct_option_ids=tuple(ids[i] for i in draft.correct),
    )
    return question, key


def to_row(question: McqQuestion, key: McqKey) -> dict[str, Any]:
    """Specific columns for exporting an existing question back into the template."""
    letters = {o.id: OPTION_LETTERS[i] for i, o in enumerate(question.options)}
    row: dict[str, Any] = {COL_QUESTION: question.text}
    for col, option in zip(OPTION_COLUMNS, question.options, strict=False):
        row[col] = option.text
    row[COL_CORRECT] = ",".join(sorted(letters[i] for i in key.correct_option_ids))
    row[COL_SELECTION] = question.selection.value
    row[COL_SCORING] = question.scoring.value
    return row
