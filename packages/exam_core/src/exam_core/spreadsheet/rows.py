"""Reading one spreadsheet row into typed values, collecting every problem instead of stopping."""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from exam_core.enums import Difficulty, IssueCode, TextDirection
from exam_core.limits import ImportLimits
from exam_core.questions.base import (
    MAX_CHAPTER,
    MAX_POINTS,
    MIN_CHAPTER,
    MIN_POINTS,
    QUESTION_ID_PATTERN,
)
from exam_core.spreadsheet.spec import (
    BOOL_FALSE,
    BOOL_TRUE,
    COL_CHAPTER,
    COL_DIFFICULTY,
    COL_DIR,
    COL_ID,
    COL_IMAGE,
    COL_POINTS,
)
from exam_core.text import FORBIDDEN, TextError, clean_text

_TRUE_WORDS = frozenset({"true", "yes", "t", "صح", "صحيح", "صواب", "نعم"})
_FALSE_WORDS = frozenset({"false", "no", "f", "خطأ", "خطا", "خاطئ", "لا"})


@dataclass(frozen=True)
class FieldProblem:
    column: str
    code: IssueCode
    message: str


class RowReader:
    def __init__(
        self, values: dict[str, Any], limits: ImportLimits, chapters: frozenset[int] | None
    ) -> None:
        self.values = values
        self.limits = limits
        self.chapters = chapters
        self.problems: list[FieldProblem] = []
        self.warnings: list[FieldProblem] = []

    @property
    def ok(self) -> bool:
        return not self.problems

    def problem(self, column: str, code: IssueCode, message: str) -> None:
        self.problems.append(FieldProblem(column, code, message))

    def warn(self, column: str, code: IssueCode, message: str) -> None:
        self.warnings.append(FieldProblem(column, code, message))

    def raw(self, key: str) -> Any:
        value = self.values.get(key)
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def text(self, key: str, *, required: bool = False, max_chars: int | None = None) -> str | None:
        value = self.raw(key)
        if value is None:
            if required:
                self.problem(key, IssueCode.REQUIRED, "is required")
            return None
        if isinstance(value, bool):
            value = BOOL_TRUE if value else BOOL_FALSE
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        try:
            return clean_text(str(value), max_chars or self.limits.text_max_chars)
        except TextError as exc:
            code = (
                IssueCode.FORBIDDEN_CHARACTER
                if exc.reason == FORBIDDEN
                else IssueCode.TEXT_TOO_LONG
            )
            self.problem(key, code, str(exc))
            return None

    def integer(
        self, key: str, *, minimum: int, maximum: int, default: int | None = None
    ) -> int | None:
        value = self.raw(key)
        if value is None:
            if default is None:
                self.problem(key, IssueCode.REQUIRED, "is required")
            return default
        number: int | None = None
        if isinstance(value, bool):
            number = None
        elif isinstance(value, int):
            number = value
        elif isinstance(value, float) and value.is_integer():
            number = int(value)
        elif isinstance(value, str):
            try:
                number = int(value.strip())  # also accepts Arabic-Indic digits
            except ValueError:
                number = None
        if number is None or not minimum <= number <= maximum:
            self.problem(
                key, IssueCode.INVALID_VALUE, f"must be a whole number from {minimum} to {maximum}"
            )
            return None
        return number

    def choice[E: StrEnum](
        self, key: str, enum_cls: type[E], *, default: E | None = None
    ) -> E | None:
        value = self.raw(key)
        if value is None:
            if default is None:
                self.problem(key, IssueCode.REQUIRED, "is required")
            return default
        normalized = str(value).strip().lower().replace(" ", "_").replace("-", "_")
        try:
            return enum_cls(normalized)
        except ValueError:
            allowed = ", ".join(m.value for m in enum_cls)
            self.problem(key, IssueCode.INVALID_VALUE, f"must be one of: {allowed}")
            return None

    def boolean(self, key: str, *, default: bool | None = None) -> bool | None:
        value = self.raw(key)
        if value is None:
            if default is None:
                self.problem(key, IssueCode.REQUIRED, "is required")
            return default
        if isinstance(value, bool):
            return value
        word = str(value).strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
        self.problem(key, IssueCode.INVALID_VALUE, "must be TRUE or FALSE")
        return None

    def common(self) -> dict[str, Any]:
        """The fields every question type shares (see `spec.leading/trailing_columns`)."""
        question_id = self.text(COL_ID, max_chars=64)
        if question_id is not None and not re.fullmatch(QUESTION_ID_PATTERN, question_id):
            self.problem(
                COL_ID, IssueCode.INVALID_VALUE, "is not a valid question ID; do not edit it"
            )
            question_id = None
        chapter = self.integer(COL_CHAPTER, minimum=MIN_CHAPTER, maximum=MAX_CHAPTER)
        if chapter is not None and self.chapters is not None and chapter not in self.chapters:
            allowed = ", ".join(str(c) for c in sorted(self.chapters))
            self.problem(COL_CHAPTER, IssueCode.INVALID_VALUE, f"must be one of: {allowed}")
        return {
            "id": question_id,
            "chapter": chapter,
            "difficulty": self.choice(COL_DIFFICULTY, Difficulty),
            "points": self.integer(COL_POINTS, minimum=MIN_POINTS, maximum=MAX_POINTS, default=1),
            "dir": self.choice(COL_DIR, TextDirection, default=TextDirection.AUTO),
            "image_name": self.text(COL_IMAGE, max_chars=255),
        }
