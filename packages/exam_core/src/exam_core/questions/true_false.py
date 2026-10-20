"""True / false statements."""

from decimal import Decimal
from typing import Any, Literal

from exam_core.enums import GradeStatus, QuestionType
from exam_core.questions.base import (
    AnswerBase,
    DraftBase,
    GradeResult,
    IdFactory,
    KeyBase,
    QuestionBase,
    make_result,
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


class TrueFalseQuestion(QuestionBase):
    type: Literal[QuestionType.TRUE_FALSE] = QuestionType.TRUE_FALSE


class TrueFalseKey(KeyBase):
    type: Literal[QuestionType.TRUE_FALSE] = QuestionType.TRUE_FALSE
    correct: bool


class TrueFalseAnswer(AnswerBase):
    type: Literal[QuestionType.TRUE_FALSE] = QuestionType.TRUE_FALSE
    value: bool | None = None


class TrueFalseDraft(DraftBase):
    type: Literal[QuestionType.TRUE_FALSE] = QuestionType.TRUE_FALSE
    correct: bool


def check_key(question: TrueFalseQuestion, key: TrueFalseKey) -> None:
    """Nothing beyond the shared ID/version/type checks."""


def grade(
    question: TrueFalseQuestion, key: TrueFalseKey, answer: TrueFalseAnswer | None
) -> GradeResult:
    if answer is None or answer.value is None:
        return make_result(question, GradeStatus.UNANSWERED)
    detail = {"selected": answer.value, "correct": key.correct}
    if answer.value is key.correct:
        return make_result(question, GradeStatus.CORRECT, Decimal(1), **detail)
    return make_result(question, GradeStatus.INCORRECT, **detail)


COL_STATEMENT = "statement"
COL_CORRECT = "correct"

SHEET = SheetSpec(
    title="True-False",
    columns=(
        *leading_columns(),
        Column(
            COL_STATEMENT, "Statement", "A statement the student marks true or false.", 48, True
        ),
        Column(
            COL_CORRECT,
            "Correct",
            "TRUE or FALSE.",
            width=10,
            required=True,
            choices=BOOL_CHOICES,
        ),
        *trailing_columns(),
    ),
    example={
        "chapter": 3,
        "difficulty": "medium",
        "statement": "المفتاح الأساسي يمكن أن يتكرر في الجدول (PRIMARY KEY).",
        "correct": "FALSE",
        "points": 1,
        "dir": "rtl",
    },
)


def parse_row(reader: RowReader) -> TrueFalseDraft | None:
    common = reader.common()
    text = reader.text(COL_STATEMENT, required=True)
    correct = reader.boolean(COL_CORRECT)
    if not reader.ok:
        return None
    return TrueFalseDraft(**common, text=text, correct=correct)


def materialize(
    draft: TrueFalseDraft,
    *,
    question_id: str,
    version: int,
    subject: str,
    image: str | None,
    new_id: IdFactory,
) -> tuple[TrueFalseQuestion, TrueFalseKey]:
    question = TrueFalseQuestion(
        **draft.common_fields(
            question_id=question_id, version=version, subject=subject, image=image
        )
    )
    return question, TrueFalseKey(question_id=question_id, version=version, correct=draft.correct)


def to_row(question: TrueFalseQuestion, key: TrueFalseKey) -> dict[str, Any]:
    return {COL_STATEMENT: question.text, COL_CORRECT: BOOL_TRUE if key.correct else BOOL_FALSE}
