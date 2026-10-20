"""Sheet layout shared by the template generator and the parser."""

from dataclasses import dataclass, field
from typing import Any

from exam_core.enums import Difficulty, TextDirection

COL_ID = "id"
COL_CHAPTER = "chapter"
COL_DIFFICULTY = "difficulty"
COL_POINTS = "points"
COL_DIR = "dir"
COL_IMAGE = "image"
BOOL_TRUE = "TRUE"
BOOL_FALSE = "FALSE"
BOOL_CHOICES = (BOOL_TRUE, BOOL_FALSE)


@dataclass(frozen=True)
class Column:
    key: str
    header: str
    help: str = ""
    width: int = 16
    required: bool = False
    choices: tuple[str, ...] | None = None
    strict_choices: bool = True  # False: dropdown suggests, but other values may be typed


@dataclass(frozen=True)
class SheetSpec:
    title: str
    columns: tuple[Column, ...]
    example: dict[str, Any] = field(default_factory=dict)

    def column(self, key: str) -> Column:
        return next(c for c in self.columns if c.key == key)

    @property
    def headers(self) -> dict[str, str]:
        return {c.header: c.key for c in self.columns}


def leading_columns() -> tuple[Column, ...]:
    return (
        Column(
            COL_ID, "ID", "Leave empty for a new question. Filled when you edit an exported bank."
        ),
        Column(COL_CHAPTER, "Chapter", "Chapter number.", width=10, required=True),
        Column(
            COL_DIFFICULTY,
            "Difficulty",
            "easy, medium or hard.",
            width=12,
            required=True,
            choices=tuple(d.value for d in Difficulty),
        ),
    )


def trailing_columns() -> tuple[Column, ...]:
    return (
        Column(COL_POINTS, "Points", "Whole number, default 1.", width=8),
        Column(
            COL_DIR,
            "Direction",
            "rtl for Arabic, ltr for English, auto to detect. Default auto.",
            width=10,
            choices=tuple(d.value for d in TextDirection),
        ),
        Column(COL_IMAGE, "Image file", "File name of a picture in the images zip (optional).", 20),
    )
