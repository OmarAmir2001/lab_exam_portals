"""Fields and helpers shared by every question type.

Three model families, kept apart on purpose:
- *public* models: what a lab and a student may see. They never hold a correct answer.
- *key* models: correct answers. They stay at the distributor.
- *answer* models: what a student submitted (option/word IDs, never letters or positions).
Drafts are what a spreadsheet row becomes before the distributor assigns IDs.
"""

import secrets
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from exam_core.enums import Difficulty, GradeStatus, QuestionType, TextDirection

QUESTION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
ITEM_ID_PATTERN = r"^[a-z0-9]{4,32}$"
SUBJECT_CODE_PATTERN = r"^[A-Za-z0-9_-]{1,32}$"
SHA256_HEX_PATTERN = r"^[0-9a-f]{64}$"

QuestionId = Annotated[str, StringConstraints(pattern=QUESTION_ID_PATTERN)]
ItemId = Annotated[str, StringConstraints(pattern=ITEM_ID_PATTERN)]
SubjectCode = Annotated[str, StringConstraints(pattern=SUBJECT_CODE_PATTERN)]
ImageRef = Annotated[str, StringConstraints(pattern=SHA256_HEX_PATTERN)]
NonBlankText = Annotated[str, StringConstraints(min_length=1)]

MIN_CHAPTER = 1
MAX_CHAPTER = 99
MIN_POINTS = 1
MAX_POINTS = 100
SCORE_QUANTUM = Decimal("0.0001")

IdFactory = Callable[[], str]


def random_item_id() -> str:
    """Opaque option/word IDs, so the ID says nothing about authoring order or correctness."""
    return secrets.token_hex(6)


def unique_ids(count: int, new_id: IdFactory) -> list[str]:
    """`count` distinct IDs from `new_id` (retries the rare collision)."""
    ids: list[str] = []
    for _ in range(count * 10):
        if len(ids) == count:
            break
        candidate = new_id()
        if candidate not in ids:
            ids.append(candidate)
    if len(ids) != count:
        raise RuntimeError("ID factory keeps returning duplicates")
    return ids


def quantize_score(value: Decimal) -> Decimal:
    return value.quantize(SCORE_QUANTUM, rounding=ROUND_HALF_UP)


class Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class QuestionBase(Strict):
    """Common student-facing fields."""

    id: QuestionId
    version: int = Field(ge=1)
    subject: SubjectCode
    chapter: int = Field(ge=MIN_CHAPTER, le=MAX_CHAPTER)
    difficulty: Difficulty
    type: QuestionType
    text: NonBlankText
    dir: TextDirection = TextDirection.AUTO
    image: ImageRef | None = None
    points: int = Field(ge=MIN_POINTS, le=MAX_POINTS)


class KeyBase(Strict):
    """Correct answers for one question version. Never leaves the distributor."""

    question_id: QuestionId
    version: int = Field(ge=1)
    type: QuestionType


class AnswerBase(Strict):
    type: QuestionType


class DraftBase(Strict):
    """A validated spreadsheet row before IDs are assigned."""

    id: QuestionId | None = None  # set when a doctor edits an exported bank
    chapter: int = Field(ge=MIN_CHAPTER, le=MAX_CHAPTER)
    difficulty: Difficulty
    type: QuestionType
    text: NonBlankText
    dir: TextDirection = TextDirection.AUTO
    image_name: str | None = None
    points: int = Field(MIN_POINTS, ge=MIN_POINTS, le=MAX_POINTS)

    def common_fields(
        self, *, question_id: str, version: int, subject: str, image: str | None
    ) -> dict[str, Any]:
        return {
            "id": question_id,
            "version": version,
            "subject": subject,
            "chapter": self.chapter,
            "difficulty": self.difficulty,
            "text": self.text,
            "dir": self.dir,
            "image": image,
            "points": self.points,
        }


class GradeResult(Strict):
    question_id: QuestionId
    version: int
    status: GradeStatus
    score: Decimal = Field(ge=0)
    max_score: Decimal = Field(gt=0)
    detail: dict[str, Any] = Field(default_factory=dict)


def make_result(
    question: QuestionBase,
    status: GradeStatus,
    fraction: Decimal = Decimal(0),
    **detail: Any,
) -> GradeResult:
    max_score = Decimal(question.points)
    return GradeResult(
        question_id=question.id,
        version=question.version,
        status=status,
        score=quantize_score(max_score * fraction),
        max_score=max_score,
        detail=detail,
    )
