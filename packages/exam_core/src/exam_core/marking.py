"""Marking a wave at the distributor: each student's paper graded against the stored keys, the
question rebuilt as the student saw it (for disputes), and the roster count check.

Pure functions, no database: the caller passes the questions and keys by (id, version). Grading
works on option and word IDs only, so the order a student was shown can never change a score.
Question versions are immutable, so marking the same results twice gives the same marks.
"""

from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from typing import Any

from exam_core.draw import SeenQuestion
from exam_core.enums import QuestionType
from exam_core.questions import AuthoredQuestion, GradeResult, grade
from exam_core.questions.base import QuestionId, Strict
from exam_core.results import ResultsPayload, SessionStatus, StudentResult

QuestionRef = tuple[str, int]  # (question id, version)

# Fields whose order the draw shuffles, per question type (see draw._shuffled_items).
_ITEM_FIELDS = {QuestionType.MCQ: "options", QuestionType.WORD_BANK: "bank"}
_NEVER_STARTED = frozenset({SessionStatus.ABSENT, SessionStatus.CHECKED_IN})


class MarkingError(ValueError):
    """The results refer to something the distributor doesn't hold. Never silently scored."""


class StudentMark(Strict):
    student_id: str
    wave: int
    status: SessionStatus
    seat: int | None
    added_at_desk: bool
    score: Decimal | None  # None: the student never started (absent, or checked in only)
    max_score: Decimal | None
    questions: tuple[GradeResult, ...] = ()  # in the order the student saw them
    ignored_answers: tuple[QuestionId, ...] = ()  # answers for questions not on their paper


def mark_student(
    record: StudentResult, bank: Mapping[QuestionRef, AuthoredQuestion]
) -> StudentMark:
    common: dict[str, Any] = {
        "student_id": record.student_id,
        "wave": record.wave,
        "status": record.status,
        "seat": record.seat,
        "added_at_desk": record.added_at_desk,
    }
    if record.status in _NEVER_STARTED:
        return StudentMark(**common, score=None, max_score=None)
    results = []
    for seen in record.seen:
        authored = _lookup(bank, seen)
        results.append(grade(authored.question, authored.key, record.answers.get(seen.question_id)))
    shown = {s.question_id for s in record.seen}
    return StudentMark(
        **common,
        score=sum((r.score for r in results), Decimal(0)),
        max_score=sum((r.max_score for r in results), Decimal(0)),
        questions=tuple(results),
        ignored_answers=tuple(sorted(set(record.answers) - shown)),
    )


def shown_question(question: Any, seen: SeenQuestion) -> Any:
    """The public question with its options or words in the order this student saw them."""
    field = _ITEM_FIELDS.get(question.type)
    if field is None:
        return question
    items = {item.id: item for item in getattr(question, field)}
    if sorted(items) != sorted(seen.item_order):
        raise MarkingError(f"the order shown for {question.id} does not fit the question")
    return question.model_copy(update={field: tuple(items[i] for i in seen.item_order)})


def _lookup(bank: Mapping[QuestionRef, AuthoredQuestion], seen: SeenQuestion) -> AuthoredQuestion:
    authored = bank.get((seen.question_id, seen.version))
    if authored is None:
        raise MarkingError(f"question {seen.question_id} version {seen.version} is not in the bank")
    return authored


# ---- the count check ----------------------------------------------------------------------


class CountIssueKind(StrEnum):
    WAVE_MISSING = "wave_missing"  # no results file for a wave that has students
    STUDENTS_MISSING = "students_missing"  # on the roster, not in the results file
    NOT_ON_ROSTER = "not_on_roster"  # in the results, not on our roster, not a desk addition
    ADDED_AT_DESK = "added_at_desk"  # added by the proctor (allowed, always reported)


class CountIssue(Strict):
    kind: CountIssueKind
    student_ids: tuple[str, ...] = ()


def check_wave(expected: frozenset[str], payload: ResultsPayload | None) -> list[CountIssue]:
    """Compare one wave's results with the roster the distributor sent for it."""
    if payload is None:
        return [CountIssue(kind=CountIssueKind.WAVE_MISSING)] if expected else []
    received = {s.student_id for s in payload.students}
    desk = {s.student_id for s in payload.students if s.added_at_desk}
    found = [
        (CountIssueKind.STUDENTS_MISSING, expected - received),
        (CountIssueKind.NOT_ON_ROSTER, received - expected - desk),
        (CountIssueKind.ADDED_AT_DESK, desk),
    ]
    return [CountIssue(kind=kind, student_ids=tuple(sorted(ids))) for kind, ids in found if ids]
