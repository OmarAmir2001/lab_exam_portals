"""Jinja2 setup. Autoescape stays on: question text comes from doctors' spreadsheets."""

import re
from pathlib import Path
from typing import Any

from exam_core.keys import fingerprint
from exam_core.questions.word_bank import MARKER
from fastapi.templating import Jinja2Templates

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


def _safe_next(value: str | None) -> str:
    """Only same-site relative paths are allowed after sign-in (no open redirects)."""
    if value and re.fullmatch(r"/[A-Za-z0-9/_\-.?=&%]*", value) and not value.startswith("//"):
        return value
    return "/subjects"


templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals.update(
    message=message,
    type_label=lambda t: QUESTION_TYPE_LABELS.get(str(t), str(t)),
    word_bank_segments=word_bank_segments,
    fingerprint=fingerprint,
)
safe_next = _safe_next
