"""Jinja2 setup. Autoescape stays on: question text comes from doctors' spreadsheets."""

import re
from pathlib import Path
from typing import Any

from exam_core.keys import fingerprint
from exam_core.questions.word_bank import MARKER
from fastapi.templating import Jinja2Templates

from distributor.controllers.marks import score_text
from distributor.web.messages import QUESTION_TYPE_LABELS, message

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"


def word_bank_segments(text: str) -> list[tuple[str, Any]]:
    """Split '[1] repeats, a [2] stores' into text and blank pieces for rendering."""
    pieces: list[tuple[str, Any]] = []
    position = 0
    for match in MARKER.finditer(text):
        if match.start() > position:
            pieces.append(("text", text[position : match.start()]))
        pieces.append(("blank", int(match.group(1))))
        position = match.end()
    if position < len(text):
        pieces.append(("text", text[position:]))
    return pieces


LATIN_LETTERS = ("A", "B", "C", "D", "E", "F")
ARABIC_LETTERS = ("أ", "ب", "ج", "د", "هـ", "و")
_STARTS_ARABIC = re.compile(r"^[^A-Za-z]*[\u0600-\u06FF]")


def option_letter(question: Any, index: int) -> str:
    """The letter the kiosk shows for an option (same rule as apps/kiosk/src/questions/
    letters.ts and text.ts): Arabic letters for a right-to-left question."""
    direction = getattr(question.dir, "value", question.dir)
    rtl = direction == "rtl" or (direction == "auto" and bool(_STARTS_ARABIC.match(question.text)))
    letters = ARABIC_LETTERS if rtl else LATIN_LETTERS
    return letters[index] if index < len(letters) else str(index + 1)


def safe_path(value: str | None, default: str) -> str:
    """Only same-site relative paths are allowed as redirect targets (no open redirects)."""
    if value and re.fullmatch(r"/[A-Za-z0-9/_\-.?=&%]*", value) and not value.startswith("//"):
        return value
    return default


def _safe_next(value: str | None) -> str:
    return safe_path(value, "/subjects")


templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals.update(
    message=message,
    type_label=lambda t: QUESTION_TYPE_LABELS.get(str(t), str(t)),
    word_bank_segments=word_bank_segments,
    fingerprint=fingerprint,
    option_letter=option_letter,
)
templates.env.filters["score"] = score_text
safe_next = _safe_next
