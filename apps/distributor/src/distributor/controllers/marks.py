"""Results for doctors and the coordinator: the roster count check, marks, CSV and disputes.

Marks are computed from the stored results each time (not stored): question versions never
change, so the same results always give the same marks, and there is no second copy to drift.
The CPU work (validating payloads and keys, grading) runs in a worker thread.

Who sees what: the coordinator sees every exam; a doctor sees the exams of subjects they own.
Anything else is "not found", so exam IDs can't be probed.
"""

import asyncio
import csv
import io
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from exam_core.marking import (
    CountIssue,
    CountIssueKind,
    MarkingError,
    StudentMark,
    check_wave,
    mark_student,
    shown_question,
)
from exam_core.questions import AuthoredQuestion, GradeResult
from exam_core.results import ResultsCounts, ResultsPayload, SessionStatus
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import AuditAction, UserRole
from distributor.models import tables as t
from distributor.models.repositories import (
    AuditRepo,
    ExamRepo,
    QuestionRepo,
    ResultsRepo,
    end_read,
)
from distributor.signals import Signal, SignalError

logger = logging.getLogger(__name__)

CSV_COLUMNS = (
    "student_id",
    "name",
    "lab",
    "wave",
    "seat",
    "status",
    "score",
    "max_score",
    "percent",
    "added_at_desk",
)
NOT_RECEIVED = "not_received"
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class WaveState(StrEnum):
    RECEIVED = "received"
    CHECK = "check"  # received, but the roster check found something to look at
    WAITING = "waiting"  # not received yet, the exam window is still open
    MISSING = "missing"  # not received and the exam window has closed


@dataclass(frozen=True)
class WaveRow:
    lab_id: str
    wave: int
    expected: int
    state: WaveState
    counts: ResultsCounts | None
    received_at: datetime | None
    issues: list[CountIssue]


@dataclass(frozen=True)
class ReportRow:
    student_id: str
    name: str | None  # None: not on our roster (desk addition)
    lab_id: str
    wave: int
    mark: StudentMark | None  # None: this wave's results have not arrived

    @property
    def status(self) -> str:
        return self.mark.status.value if self.mark else NOT_RECEIVED

    @property
    def percent(self) -> Decimal | None:
        if self.mark is None or self.mark.score is None or not self.mark.max_score:
            return None
        return (self.mark.score * 100 / self.mark.max_score).quantize(Decimal("0.1"))


@dataclass(frozen=True)
class ExamReport:
    exam: t.Exam
    subject: str
    waves: list[WaveRow]
    rows: list[ReportRow]

    @property
    def problems(self) -> int:
        """Waves that need a look: missing, or received with a roster mismatch."""
        return sum(w.state in (WaveState.CHECK, WaveState.MISSING) for w in self.waves)

    @property
    def waves_received(self) -> int:
        return sum(w.counts is not None for w in self.waves)

    @property
    def submitted(self) -> int:
        return sum(r.status == SessionStatus.SUBMITTED for r in self.rows)

    @property
    def average_percent(self) -> Decimal | None:
        """Over the students who started (absent and never-started students are not zeros)."""
        values = [r.percent for r in self.rows if r.percent is not None]
        if not values:
            return None
        return (sum(values, Decimal(0)) / len(values)).quantize(Decimal("0.1"))


@dataclass(frozen=True)
class QuestionReview:
    number: int
    question: Any  # the public question, options/words in the order the student saw them
    key: Any
    answer: Any | None
    result: GradeResult


@dataclass(frozen=True)
class StudentReview:
    exam: t.Exam
    subject: str
    row: ReportRow
    results_id: str
    questions: list[QuestionReview] = field(default_factory=list)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    seat_moves: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Loaded:
    exam: t.Exam
    subject: str
    roster: list[t.RosterEntry]
    waves: list[t.ExamWave]
    files: list[t.ResultsFile]
    bank: dict[tuple[str, int], dict[str, Any]]


def score_text(value: Decimal | None) -> str:
    """2.5 not 2.5000; whole numbers without a point. Empty for "no score"."""
    if value is None:
        return ""
    return f"{value.quantize(Decimal('0.01')).normalize():f}"


def csv_safe(value: str) -> str:
    """Spreadsheets run cells that start with = + - @ as formulas: neutralise them."""
    return "'" + value if value.startswith(_FORMULA_START) else value


class MarksController:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ---- the list ---------------------------------------------------------------------------

    async def exams(
        self, user: t.User, *, archived: bool = False
    ) -> list[tuple[t.Exam, str, int, int]]:
        """(exam, subject, waves received, waves expected) for every exam this user may see."""
        exams = await ExamRepo(self.session).visible_to(
            user.id, everything=user.role is UserRole.ADMIN, archived=archived
        )
        progress = await ResultsRepo(self.session).progress([e.id for e, _ in exams])
        await end_read(self.session)
        return [(exam, code, *progress[exam.id]) for exam, code in exams]

    # ---- one exam ---------------------------------------------------------------------------

    async def report(self, exam_id: str, user: t.User, now: datetime) -> ExamReport:
        loaded = await self._load(exam_id, user)
        return await _marking(_build_report, loaded, now)

    async def csv_export(self, exam_id: str, user: t.User, now: datetime) -> tuple[str, bytes]:
        report = await self.report(exam_id, user, now)
        async with self.session.begin():
            await AuditRepo(self.session).record(
                user.username, AuditAction.RESULTS_EXPORTED, exam_id=exam_id, rows=len(report.rows)
            )
        return f"{exam_id}-results.csv", _csv(report)

    async def review(self, exam_id: str, student_id: str, user: t.User) -> StudentReview:
        loaded = await self._load(exam_id, user)
        review = await _marking(_build_review, loaded, student_id)
        if review is None:
            raise SignalError(Signal.NOT_FOUND)
        return review

    async def image(self, exam_id: str, digest: str, user: t.User) -> t.Image:
        """A picture from this exam's subject, for the dispute view (coordinators own none)."""
        exam, _ = await self._visible_exam(exam_id, user)
        image = await self.session.scalar(
            select(t.Image)
            .join(t.Question, t.Question.image_sha256 == t.Image.sha256)
            .where(t.Image.sha256 == digest, t.Question.subject_id == exam.subject_id)
            .limit(1)
        )
        await end_read(self.session)
        if image is None:
            raise SignalError(Signal.NOT_FOUND)
        return image

    # ---- loading ----------------------------------------------------------------------------

    async def _visible_exam(self, exam_id: str, user: t.User) -> tuple[t.Exam, str]:
        exam = await ExamRepo(self.session).get(exam_id)
        if exam is None:
            raise SignalError(Signal.NOT_FOUND)
        subject = await self.session.get(t.Subject, exam.subject_id)
        if subject is None:
            raise SignalError(Signal.NOT_FOUND)
        if user.role is not UserRole.ADMIN and not await self._owns(subject.id, user.id):
            raise SignalError(Signal.NOT_FOUND)
        return exam, subject.code

    async def _owns(self, subject_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        owner = await self.session.get(t.SubjectOwner, (subject_id, user_id))
        return owner is not None

    async def _load(self, exam_id: str, user: t.User) -> _Loaded:
        exam, subject = await self._visible_exam(exam_id, user)
        exams = ExamRepo(self.session)
        roster = await exams.full_roster(exam_id)
        waves = await exams.all_waves(exam_id)
        files = await ResultsRepo(self.session).for_exam(exam_id)
        refs = {
            (seen["question_id"], seen["version"])
            for f in files
            for student in f.payload["students"]
            for seen in student["seen"]
        }
        questions = await QuestionRepo(self.session).by_refs(refs)
        await end_read(self.session)
        bank = {(q.id, q.version): {"question": q.public, "key": q.key} for q in questions}
        return _Loaded(exam, subject, roster, waves, files, bank)


# ---- pure work, run in a thread -----------------------------------------------------------


async def _marking[**P, R](work: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    try:
        return await asyncio.to_thread(work, *args, **kwargs)
    except MarkingError as exc:
        logger.error("results.marking_failed: %s", exc)
        raise SignalError(Signal.MARKING_FAILED, str(exc)) from exc


def _authored(
    bank: dict[tuple[str, int], dict[str, Any]],
) -> dict[tuple[str, int], AuthoredQuestion]:
    return {ref: AuthoredQuestion.model_validate(raw) for ref, raw in bank.items()}


def _payloads(files: Sequence[t.ResultsFile]) -> dict[tuple[str, int], ResultsPayload]:
    return {(f.lab_id, f.wave): ResultsPayload.model_validate(f.payload) for f in files}


def _build_report(loaded: _Loaded, now: datetime) -> ExamReport:
    bank = _authored(loaded.bank)
    payloads = _payloads(loaded.files)
    received_at = {(f.lab_id, f.wave): f.received_at for f in loaded.files}
    expected: dict[tuple[str, int], set[str]] = {(w.lab_id, w.number): set() for w in loaded.waves}
    for entry in loaded.roster:
        expected.setdefault((entry.lab_id, entry.wave), set()).add(entry.student_id)

    waves = []
    for (lab_id, number), ids in sorted(expected.items()):
        payload = payloads.get((lab_id, number))
        if payload is None and not ids:
            continue  # an empty wave: nothing to expect
        issues = check_wave(frozenset(ids), payload)
        if payload is None:
            state = WaveState.MISSING if now >= loaded.exam.valid_until else WaveState.WAITING
        elif any(i.kind is not CountIssueKind.ADDED_AT_DESK for i in issues):
            state = WaveState.CHECK
        else:
            state = WaveState.RECEIVED
        waves.append(
            WaveRow(
                lab_id=lab_id,
                wave=number,
                expected=len(ids),
                state=state,
                counts=payload.counts if payload else None,
                received_at=received_at.get((lab_id, number)),
                issues=issues,
            )
        )

    names = {e.student_id: e.name for e in loaded.roster}
    rows: dict[str, ReportRow] = {
        e.student_id: ReportRow(e.student_id, e.name, e.lab_id, e.wave, None) for e in loaded.roster
    }
    for (lab_id, number), payload in payloads.items():
        for record in payload.students:
            rows[record.student_id] = ReportRow(
                record.student_id,
                names.get(record.student_id),
                lab_id,
                number,
                mark_student(record, bank),
            )
    return ExamReport(
        exam=loaded.exam,
        subject=loaded.subject,
        waves=waves,
        rows=[rows[k] for k in sorted(rows)],
    )


def _build_review(loaded: _Loaded, student_id: str) -> StudentReview | None:
    bank = _authored(loaded.bank)
    names = {e.student_id: e.name for e in loaded.roster}
    for file in loaded.files:
        payload = ResultsPayload.model_validate(file.payload)
        record = next((s for s in payload.students if s.student_id == student_id), None)
        if record is None:
            continue
        mark = mark_student(record, bank)
        questions = []
        for number, (seen, result) in enumerate(zip(record.seen, mark.questions, strict=True), 1):
            authored = bank[(seen.question_id, seen.version)]
            questions.append(
                QuestionReview(
                    number=number,
                    question=shown_question(authored.question, seen),
                    key=authored.key,
                    answer=record.answers.get(seen.question_id),
                    result=result,
                )
            )
        row = ReportRow(student_id, names.get(student_id), file.lab_id, file.wave, mark)
        return StudentReview(
            loaded.exam,
            loaded.subject,
            row,
            file.results_id,
            questions,
            started_at=record.started_at,
            ended_at=record.ended_at,
            seat_moves=record.seat_moves,
        )
    entry = next((e for e in loaded.roster if e.student_id == student_id), None)
    if entry is None:
        return None
    row = ReportRow(entry.student_id, entry.name, entry.lab_id, entry.wave, None)
    return StudentReview(loaded.exam, loaded.subject, row, results_id="")


def _csv(report: ExamReport) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for row in report.rows:
        mark = row.mark
        writer.writerow(
            [
                row.student_id,
                csv_safe(row.name or ""),
                row.lab_id,
                row.wave,
                mark.seat if mark and mark.seat else "",
                row.status,
                score_text(mark.score if mark else None),
                score_text(mark.max_score if mark else None),
                score_text(row.percent),
                "yes" if mark and mark.added_at_desk else "",
            ]
        )
    return out.getvalue().encode("utf-8-sig")  # the BOM makes Excel read Arabic names correctly
