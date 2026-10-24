"""The exam engine: one spreadsheet row per exam -> exams created, rosters fetched from the roster
source and split over labs and waves by working PCs, wave times set, passwords made, packages
built. It stops there: a person reviews and publishes.

This part is pure (the plan file, splitting students, times); `ExamEngine` below does the work.
"""

import asyncio
import dataclasses
import hashlib
import io
import math
import re
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from exam_core.ids import validate_lab_id
from exam_core.keys import PrivateKeyBundle
from exam_core.limits import ImportLimits
from exam_core.spreadsheet.parser import check_xlsx_container
from exam_core.text import TextError, clean_text
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from distributor.controllers.exams import ExamController, ExamError, RosterRow
from distributor.controllers.roster_source import (
    COURSE_CODE_RE,
    RosterSource,
    RosterSourceError,
    SourceStudent,
)
from distributor.enums import AuditAction, RecipeStatus
from distributor.models import tables as t
from distributor.models.repositories import (
    AuditRepo,
    ExamRepo,
    LabRepo,
    RecipeRepo,
    SubjectRepo,
    end_read,
)
from distributor.settings import Settings
from distributor.signals import Signal, SignalError

PLAN_FORMAT_VERSION = 1
PLAN_KIND = "exam_plan"
PLAN_SHEET = "Exams"
META_SHEET = "_meta"
MAX_PLAN_ROWS = 200
EXAM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TERM_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
GAP_AFTER_EXAM_MINUTES = 15  # default time between one wave's end and the next one's start
WINDOW_AFTER_LAST_WAVE = timedelta(hours=2)

# (column, required, help shown on the header)
_COLUMNS: tuple[tuple[str, bool, str], ...] = (
    ("exam_id", True, "Unique, e.g. cs101-final-2026. Letters, digits, - or _."),
    ("subject", True, "Subject code as on the console, e.g. CS101."),
    ("recipe", True, "Name of an approved recipe of that subject."),
    ("title", True, "What students and proctors see, e.g. CS101 Final."),
    ("date", True, "Exam day (a date cell, or YYYY-MM-DD)."),
    ("first_wave_start", True, "Start of wave 1, local time (a time cell, or HH:MM)."),
    ("duration_minutes", True, "Each student's time, in minutes."),
    ("labs", True, "Lab IDs separated by commas, e.g. lab-2305, lab-2306."),
    (
        "wave_gap_minutes",
        False,
        f"Minutes from one wave's start to the next. Empty: duration + {GAP_AFTER_EXAM_MINUTES}.",
    ),
    ("course_code", False, "The course in the roster source. Empty: the subject code."),
    ("term", False, "Term for the roster source, e.g. 2026-fall. Empty: the current term."),
)
PLAN_COLUMNS = tuple(name for name, _, _ in _COLUMNS)
_REQUIRED = {name for name, required, _ in _COLUMNS if required}

INSTRUCTIONS = (
    ("Exam plan: one row per exam", "خطة الامتحانات: صف واحد لكل امتحان"),
    ("", ""),
    (
        "Fill the Exams sheet. Red headers are required; hover a header for help.",
        "املأ ورقة Exams. العناوين الحمراء مطلوبة؛ مرّر المؤشر على العنوان للمساعدة.",
    ),
    (
        "Students come from the roster source for each course; they are split over the "
        "listed labs by working PCs, in as few waves as possible.",
        "يُجلب الطلاب من مصدر القوائم لكل مقرر، ويوزَّعون على المعامل المذكورة حسب "
        "الأجهزة العاملة في أقل عدد من الدفعات.",
    ),
    (
        "Wave 1 starts at first_wave_start; each next wave starts wave_gap_minutes later.",
        "تبدأ الدفعة الأولى في first_wave_start، وكل دفعة تالية بعد wave_gap_minutes.",
    ),
    (
        "Upload: Admin console > Exam engine. You see a check first; nothing is created until "
        "you press Create. Exams are built, not published: review and publish each one.",
        "الرفع: لوحة الإدارة > محرك الامتحانات. يظهر فحص أولًا ولا يُنشأ شيء حتى تضغط "
        "إنشاء. تُبنى الامتحانات ولا تُنشر: راجع كل امتحان ثم انشره.",
    ),
    (
        "Uploading the same plan again skips exams that already exist.",
        "رفع الخطة نفسها مرة أخرى يتخطى الامتحانات الموجودة.",
    ),
    (
        "Rows 2-11 of the Exams sheet are EXAMPLES (hover the first cell to see what each shows). "
        "Overwrite them with your exams or delete them; an unchanged example is refused.",
        "الصفوف 2-11 في ورقة Exams أمثلة (مرّر المؤشر على أول خلية لترى ما يوضحه الصف). اكتب "
        "امتحاناتك فوقها أو احذفها؛ المثال الذي لم يتغير يُرفض.",
    ),
)

_HEADER_FONT = Font(bold=True, color="FFFFFF")
_REQUIRED_FILL = PatternFill("solid", fgColor="9C2B2B")
_OPTIONAL_FILL = PatternFill("solid", fgColor="475569")


class PlanError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class PlanRow:
    row: int
    exam_id: str
    subject: str
    recipe: str
    title: str
    date: date
    first_wave_start: time
    duration_minutes: int
    wave_gap_minutes: int
    labs: tuple[str, ...]
    course_code: str
    term: str | None


# ---- the template -----------------------------------------------------------------------------


def build_plan_template(*, examples: bool = True) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = PLAN_SHEET
    for col, (name, required, help_text) in enumerate(_COLUMNS, start=1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.font = _HEADER_FONT
        cell.fill = _REQUIRED_FILL if required else _OPTIONAL_FILL
        cell.comment = Comment(("Required. " if required else "Optional. ") + help_text, "Momtahan")
        ws.column_dimensions[cell.column_letter].width = 22 if name != "title" else 30
    for row in range(2, MAX_PLAN_ROWS + 2):
        ws.cell(row=row, column=PLAN_COLUMNS.index("date") + 1).number_format = "yyyy-mm-dd"
        ws.cell(row=row, column=PLAN_COLUMNS.index("first_wave_start") + 1).number_format = "hh:mm"
        for name in ("exam_id", "subject", "labs", "course_code", "term"):
            ws.cell(row=row, column=PLAN_COLUMNS.index(name) + 1).number_format = "@"
    ws.freeze_panes = "A2"

    help_ws = wb.create_sheet("Instructions")
    for en, ar in INSTRUCTIONS:
        help_ws.append([en, ar])
    help_ws.column_dimensions["A"].width = 90
    help_ws.column_dimensions["B"].width = 90
    for row in help_ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    help_ws["A1"].font = Font(bold=True)

    if examples:
        _write_plan_examples(ws)

    meta = wb.create_sheet(META_SHEET)
    meta.append(["format_version", PLAN_FORMAT_VERSION])
    meta.append(["kind", PLAN_KIND])
    meta.sheet_state = "hidden"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# Ten filled rows, one lesson each, in rows 2-11 of a new template's Exams sheet. A row left as
# its example (same exam ID and title) is refused, so examples never become exams.
PLAN_EXAMPLES: tuple[tuple[dict[str, Any], str], ...] = (
    (
        {
            "exam_id": "cs101-final-2026",
            "subject": "CS101",
            "recipe": "Final",
            "title": "CS101 Final",
            "date": date(2027, 1, 10),
            "first_wave_start": time(9, 0),
            "duration_minutes": 60,
            "labs": "lab-2305, lab-2306",
        },
        "Only the required columns. Two labs: students are split over them by working PCs. "
        "Waves every 75 minutes (60 + 15); students come from course CS101 (the subject).",
    ),
    (
        {
            "exam_id": "cs101-makeup-2026",
            "subject": "CS101",
            "recipe": "Final",
            "title": "CS101 Final (make-up)",
            "date": date(2027, 1, 24),
            "first_wave_start": time(11, 0),
            "duration_minutes": 60,
            "labs": "lab-2305",
        },
        "A make-up in one lab: a new exam ID, the same subject and recipe.",
    ),
    (
        {
            "exam_id": "is201-midterm",
            "subject": "IS201",
            "recipe": "Midterm",
            "title": "قواعد البيانات - منتصف الفصل",
            "date": date(2027, 1, 11),
            "first_wave_start": time(10, 30),
            "duration_minutes": 45,
            "labs": "lab-2306",
        },
        "An Arabic title is fine. Times are local (the server's time zone).",
    ),
    (
        {
            "exam_id": "cs102-quiz-1",
            "subject": "CS102",
            "recipe": "Quiz",
            "title": "CS102 Quiz 1",
            "date": date(2027, 1, 12),
            "first_wave_start": time(8, 30),
            "duration_minutes": 20,
            "labs": "lab-2305",
            "wave_gap_minutes": 30,
        },
        "wave_gap_minutes 30: waves start at 08:30, 09:00, 09:30 ... (at least the duration).",
    ),
    (
        {
            "exam_id": "cs101-sec-a",
            "subject": "CS101",
            "recipe": "Lab test",
            "title": "CS101 Lab test (section A)",
            "date": date(2027, 1, 13),
            "first_wave_start": time(9, 0),
            "duration_minutes": 30,
            "labs": "lab-2305",
            "course_code": "CS101-A",
        },
        "course_code: fetch only section A's students (as the roster source names it).",
    ),
    (
        {
            "exam_id": "cs101-sec-b",
            "subject": "CS101",
            "recipe": "Lab test",
            "title": "CS101 Lab test (section B)",
            "date": date(2027, 1, 13),
            "first_wave_start": time(13, 0),
            "duration_minutes": 30,
            "labs": "lab-2305",
            "course_code": "CS101-B",
        },
        "Section B the same day, after section A: the same lab can't hold two exams at once.",
    ),
    (
        {
            "exam_id": "ma201-final",
            "subject": "MA201",
            "recipe": "Final",
            "title": "MA201 Final",
            "date": "2027-01-14",
            "first_wave_start": "09:00",
            "duration_minutes": 90,
            "labs": "lab-2305; lab-2306; lab-2307",
        },
        "Date and time typed as text (YYYY-MM-DD, HH:MM) also work. Labs separated by ; or ,.",
    ),
    (
        {
            "exam_id": "cs201-final-retake",
            "subject": "CS201",
            "recipe": "Final",
            "title": "CS201 Final (retake)",
            "date": date(2027, 2, 2),
            "first_wave_start": time(10, 0),
            "duration_minutes": 60,
            "labs": "lab-2306",
            "term": "2026-fall",
        },
        "term: students of an earlier term (as the roster source names terms). Empty: current.",
    ),
    (
        {
            "exam_id": "is301-practical",
            "subject": "IS301",
            "recipe": "Practical",
            "title": "IS301 Practical",
            "date": date(2027, 1, 15),
            "first_wave_start": time(15, 0),
            "duration_minutes": 120,
            "labs": "lab-2307",
            "wave_gap_minutes": 150,
            "course_code": "IS301",
            "term": "2027-spring",
        },
        "Every optional column filled: a long exam with a 30-minute break between waves.",
    ),
    (
        {
            "exam_id": "cs101-evening",
            "subject": "CS101",
            "recipe": "Final",
            "title": "CS101 Final (evening)",
            "date": date(2027, 1, 10),
            "first_wave_start": time(18, 0),
            "duration_minutes": 60,
            "labs": "lab-2305",
        },
        "Same day and lab as the first example, in the evening: allowed once that exam's "
        "last wave has ended (the check tells you if a lab is still busy).",
    ),
)


def _example_rows() -> frozenset[PlanRow]:
    """The examples as parsed rows (row number 0), to recognise one left exactly as it was."""
    rows = set()
    for values, _ in PLAN_EXAMPLES:
        problems: list[str] = []
        row = _plan_row(0, values, problems)
        if row is None:  # a broken example is a bug: the template test catches it
            raise RuntimeError(f"plan example {values.get('exam_id')}: {problems}")
        rows.add(row)
    return frozenset(rows)


def _write_plan_examples(ws: Any) -> None:
    """The examples in the Exams sheet itself, each explained in a note on its first cell."""
    for number, (row, explanation) in enumerate(PLAN_EXAMPLES, start=2):
        for col, name in enumerate(PLAN_COLUMNS, start=1):
            cell = ws.cell(row=number, column=col, value=row.get(name))
            if isinstance(cell.value, str):
                cell.data_type = "s"
        note = f"EXAMPLE: {explanation} Overwrite or delete this row."
        ws.cell(row=number, column=1).comment = Comment(note, "Momtahan")


# ---- reading a plan ---------------------------------------------------------------------------


def parse_plan(xlsx: bytes, limits: ImportLimits) -> list[PlanRow]:
    """Every problem at once, with its row; nothing is returned unless the whole plan is clean."""
    problem = check_xlsx_container(xlsx, limits)
    if problem is not None:
        raise PlanError([problem.message])
    try:
        wb = load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    except Exception as exc:  # corrupt files raise many types; this is the file boundary
        raise PlanError(["the plan is not a readable .xlsx file"]) from exc
    try:
        meta = (
            {r[0]: r[1] for r in wb[META_SHEET].iter_rows(values_only=True) if r and r[0]}
            if META_SHEET in wb.sheetnames
            else {}
        )
        if meta.get("kind") != PLAN_KIND or PLAN_SHEET not in wb.sheetnames:
            raise PlanError(["this is not an exam plan: start from the plan template"])
        if meta.get("format_version") != PLAN_FORMAT_VERSION:
            raise PlanError(
                [f"plan format_version {meta.get('format_version')!r}: download a new template"]
            )
        rows = wb[PLAN_SHEET].iter_rows(values_only=True)
        header = [str(c).strip().lower() if c is not None else "" for c in next(rows, ())]
        missing = _REQUIRED - set(header)
        if missing:
            raise PlanError([f"missing columns: {', '.join(sorted(missing))}"])
        index = {name: header.index(name) for name in PLAN_COLUMNS if name in header}
        problems: list[str] = []
        parsed: list[PlanRow] = []
        seen: set[str] = set()
        for number, cells in enumerate(rows, start=2):
            values = {k: cells[i] if i < len(cells) else None for k, i in index.items()}
            if all(v is None or str(v).strip() == "" for v in values.values()):
                continue
            if len(parsed) + len(problems) >= MAX_PLAN_ROWS:
                problems.append(f"more than {MAX_PLAN_ROWS} exams in one plan")
                break
            row = _plan_row(number, values, problems)
            if row is None:
                continue
            if dataclasses.replace(row, row=0) in _EXAMPLE_ROWS:
                problems.append(
                    f"row {number}: this is the template's example ({row.exam_id}): write your "
                    "exam over it, or delete the row"
                )
                continue
            if row.exam_id in seen:
                problems.append(f"row {number}: exam {row.exam_id} is listed twice")
                continue
            seen.add(row.exam_id)
            parsed.append(row)
    finally:
        wb.close()
    if problems:
        raise PlanError(problems)
    if not parsed:
        raise PlanError(["the plan has no exams"])
    return parsed


def _text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip() if value is not None else ""


def _plan_row(number: int, v: dict[str, Any], problems: list[str]) -> PlanRow | None:
    found: list[str] = []

    def bad(column: str, message: str) -> None:
        found.append(f"row {number}: {column} {message}")

    exam_id = _text(v.get("exam_id"))
    if not EXAM_ID_RE.fullmatch(exam_id):
        bad("exam_id", "must be letters, digits, - or _ (up to 64)")
    subject = _text(v.get("subject"))
    if not subject:
        bad("subject", "is required")
    recipe = _text(v.get("recipe"))
    if not recipe:
        bad("recipe", "is required")
    title = ""
    try:
        title = clean_text(_text(v.get("title")), 200)
    except TextError as exc:
        bad("title", str(exc))
    if not title:
        bad("title", "is required")
    day = _date(v.get("date"))
    if day is None:
        bad("date", "must be a date (YYYY-MM-DD)")
    start = _time(v.get("first_wave_start"))
    if start is None:
        bad("first_wave_start", "must be a time (HH:MM)")
    duration = _whole(v.get("duration_minutes"))
    if duration is None or not 1 <= duration <= 600:
        bad("duration_minutes", "must be a whole number of minutes, 1 to 600")
    gap_raw = v.get("wave_gap_minutes")
    gap = _whole(gap_raw) if _text(gap_raw) else None
    if _text(gap_raw) and gap is None:
        bad("wave_gap_minutes", "must be a whole number of minutes")
    if duration is not None and gap is None and not _text(gap_raw):
        gap = duration + GAP_AFTER_EXAM_MINUTES
    if duration is not None and gap is not None and gap < duration:
        bad(
            "wave_gap_minutes",
            f"({gap}) is shorter than the exam ({duration}): waves would overlap",
        )
    labs: list[str] = []
    for part in re.split(r"[,\s;]+", _text(v.get("labs"))):
        if not part:
            continue
        try:
            lab = validate_lab_id(part)
        except ValueError:
            bad("labs", f"has a bad lab ID {part!r}")
            continue
        if lab not in labs:
            labs.append(lab)
    if not labs:
        bad("labs", "needs at least one lab ID")
    course = _text(v.get("course_code")) or subject
    if course and not COURSE_CODE_RE.fullmatch(course):
        bad("course_code", "must be letters, digits, - or _ (up to 20)")
    term = _text(v.get("term")) or None
    if term is not None and not TERM_RE.fullmatch(term):
        bad("term", "must be letters, digits, '.', - or _ (up to 32)")
    if found or day is None or start is None or duration is None or gap is None:
        problems.extend(found)
        return None
    return PlanRow(
        row=number,
        exam_id=exam_id,
        subject=subject,
        recipe=recipe,
        title=title,
        date=day,
        first_wave_start=start,
        duration_minutes=duration,
        wave_gap_minutes=gap,
        labs=tuple(labs),
        course_code=course,
        term=term,
    )


def _date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(_text(value))
    except ValueError:
        return None


def _time(value: Any) -> time | None:
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, float) and 0 <= value < 1:  # Excel's fraction of a day
        minutes = round(value * 24 * 60)
        return time(minutes // 60, minutes % 60)
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", _text(value))
    if match and int(match[1]) < 24 and int(match[2]) < 60:
        return time(int(match[1]), int(match[2]))
    return None


def _whole(value: Any) -> int | None:
    try:
        number = float(_text(value))
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


_EXAMPLE_ROWS = _example_rows()


# ---- splitting students and timing waves ------------------------------------------------------


def split_students(
    student_ids: Sequence[str], labs: Sequence[tuple[str, int]]
) -> dict[str, list[list[str]]]:
    """Students (in ID order) over labs in proportion to their working PCs, in as few waves as
    the labs together allow, each lab's waves as even as possible. lab -> waves -> students."""
    total = sum(capacity for _, capacity in labs)
    if total < 1 or any(capacity < 0 for _, capacity in labs):
        raise ValueError("the labs have no working PCs")
    ordered = sorted(student_ids)
    n = len(ordered)
    waves = max(1, math.ceil(n / total))
    shares = [n * capacity / total for _, capacity in labs]
    quotas = [math.floor(s) for s in shares]
    by_fraction = sorted(range(len(labs)), key=lambda i: (quotas[i] - shares[i], i))
    for i in by_fraction[: n - sum(quotas)]:  # largest remainders get the leftover students
        quotas[i] += 1
    out: dict[str, list[list[str]]] = {}
    position = 0
    for (lab_id, _), quota in zip(labs, quotas, strict=True):
        mine = ordered[position : position + quota]
        position += quota
        if not mine:
            continue
        base, extra = divmod(len(mine), waves)
        sizes = [base + (1 if w < extra else 0) for w in range(waves)]
        groups, at = [], 0
        for size in sizes:
            if size:
                groups.append(mine[at : at + size])
                at += size
        out[lab_id] = groups
    return out


def wave_starts(row: PlanRow, waves: int, zone: ZoneInfo) -> list[datetime]:
    """Each wave's start, in UTC (the plan's times are local)."""
    first = datetime.combine(row.date, row.first_wave_start, tzinfo=zone)
    gap = timedelta(minutes=row.wave_gap_minutes)
    return [(first + gap * w).astimezone(UTC) for w in range(waves)]


def exam_window(
    row: PlanRow, starts: Sequence[datetime], zone: ZoneInfo
) -> tuple[datetime, datetime]:
    """When the packages may be used: the exam day (local), stretched past midnight if the last
    wave needs it."""
    day_start = datetime.combine(row.date, time(0), tzinfo=zone)
    day_end = datetime.combine(row.date + timedelta(days=1), time(0), tzinfo=zone)
    last_end = starts[-1] + timedelta(minutes=row.duration_minutes) + WINDOW_AFTER_LAST_WAVE
    return day_start.astimezone(UTC), max(day_end.astimezone(UTC), last_end)


# ---- the engine -------------------------------------------------------------------------------


class RowStatus(StrEnum):
    READY = "ready"
    EXISTS = "exists"  # created before (an earlier run of this plan, or by hand): skipped
    PROBLEM = "problem"


@dataclass
class LabShare:
    lab_id: str
    students: int
    waves: int


@dataclass
class RowCheck:
    row: int
    exam_id: str
    title: str
    subject: str
    day: str
    status: RowStatus
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    students: int = 0
    labs: list[LabShare] = field(default_factory=list)
    starts: list[str] = field(default_factory=list)  # each wave's start, ISO, UTC


@dataclass
class _Prepared:
    """What applying a ready row needs (kept in memory only: it holds students)."""

    plan: PlanRow
    split: dict[str, list[list[SourceStudent]]]
    starts: list[datetime]


class EngineError(ValueError):
    pass


def _overlaps(a: tuple[datetime, datetime], b: tuple[datetime, datetime]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


class ExamEngine:
    def __init__(
        self, session: AsyncSession, settings: Settings, source: RosterSource | None
    ) -> None:
        self.session = session
        self.settings = settings
        self.source = source

    # ---- plans ------------------------------------------------------------------------------

    async def upload(self, filename: str, data: bytes, actor: str) -> uuid.UUID:
        """Store a plan that reads cleanly (PlanError lists every problem otherwise)."""
        rows = await asyncio.to_thread(parse_plan, data, self.settings.import_limits)
        async with self.session.begin():
            plan = t.ExamPlan(
                filename=(filename or "plan.xlsx")[:200],
                sha256=hashlib.sha256(data).hexdigest(),
                data=data,
                uploaded_by=actor,
            )
            self.session.add(plan)
            await self.session.flush()
            await AuditRepo(self.session).record(
                actor,
                AuditAction.EXAM_PLAN_UPLOADED,
                plan_id=str(plan.id),
                filename=plan.filename,
                exams=[r.exam_id for r in rows],
            )
            return plan.id

    async def recent(self, limit: int = 20) -> list[t.ExamPlan]:
        stmt = (
            select(t.ExamPlan)
            .options(defer(t.ExamPlan.data))
            .order_by(t.ExamPlan.uploaded_at.desc())
            .limit(limit)
        )
        rows = list((await self.session.scalars(stmt)).all())
        await end_read(self.session)
        return rows

    async def get(self, plan_id: uuid.UUID) -> t.ExamPlan:
        plan = await self.session.get(t.ExamPlan, plan_id)
        await end_read(self.session)
        if plan is None:
            raise SignalError(Signal.NOT_FOUND)
        return plan

    # ---- check ------------------------------------------------------------------------------

    async def check(self, plan_id: uuid.UUID) -> dict[str, Any]:
        """Check every row against the console and the roster source. Writes nothing but the
        report."""
        plan = await self.get(plan_id)
        rows = await asyncio.to_thread(parse_plan, plan.data, self.settings.import_limits)
        checks, _ = await self._check(rows)
        report = _report(checks, self.source)
        async with self.session.begin():
            stored = await self.session.get(t.ExamPlan, plan_id)
            if stored is not None:
                stored.check_report = report
                stored.checked_at = datetime.now(UTC)
        return report

    async def _check(self, rows: list[PlanRow]) -> tuple[list[RowCheck], dict[str, _Prepared]]:
        zone = self.settings.zone
        exams = ExamRepo(self.session)
        checks: list[RowCheck] = []
        todo: list[tuple[RowCheck, PlanRow]] = []
        lab_state: dict[str, int | str] = {}  # working PCs, or why the lab can't be used
        booked: dict[str, list[tuple[str, tuple[datetime, datetime]]]] = {}
        for row in rows:
            check = RowCheck(
                row.row,
                row.exam_id,
                row.title,
                row.subject,
                row.date.isoformat(),
                RowStatus.READY,
            )
            checks.append(check)
            if await exams.get(row.exam_id) is not None:
                check.status = RowStatus.EXISTS
                continue
            subject = await SubjectRepo(self.session).by_code(row.subject)
            if subject is None:
                check.problems.append(f"no subject {row.subject}")
            else:
                recipe = await RecipeRepo(self.session).by_name(subject.id, row.recipe)
                if recipe is None or recipe.status is not RecipeStatus.APPROVED:
                    check.problems.append(f"no approved recipe {row.recipe!r} for {row.subject}")
            for lab_id in row.labs:
                if lab_id not in lab_state:
                    lab_state[lab_id] = await self._lab_state(lab_id)
                    booked[lab_id] = [
                        (exam_id, (start, start + timedelta(seconds=seconds)))
                        for exam_id, start, seconds in await exams.scheduled_in_lab(lab_id)
                    ]
                if isinstance(lab_state[lab_id], str):
                    check.problems.append(str(lab_state[lab_id]))
            todo.append((check, row))
        await end_read(self.session)

        if todo and self.source is None:
            for check, _ in todo:
                check.problems.append("no roster source is set up (DISTRIBUTOR_ROSTER_SOURCE)")
        rosters: dict[tuple[str, str | None], list[SourceStudent] | RosterSourceError] = {}
        if self.source is not None:
            keys = sorted({(r.course_code, r.term) for _, r in todo}, key=str)
            limit = asyncio.Semaphore(4)

            async def fetch(key: tuple[str, str | None]) -> None:
                async with limit:
                    try:
                        rosters[key] = await self.source.students(*key)  # type: ignore[union-attr]
                    except RosterSourceError as exc:
                        rosters[key] = exc

            await asyncio.gather(*(fetch(key) for key in keys))

        prepared: dict[str, _Prepared] = {}
        sitting: list[tuple[RowCheck, set[str], tuple[datetime, datetime]]] = []
        for check, row in todo:
            got = rosters.get((row.course_code, row.term))
            if isinstance(got, RosterSourceError):
                check.problems.append(f"roster for {row.course_code}: {got}")
            if check.problems or not isinstance(got, list):
                continue
            labs = [(lab_id, int(lab_state[lab_id])) for lab_id in row.labs]
            if sum(c for _, c in labs) < 1:
                check.problems.append("the labs have no working PCs")
                continue
            by_id = {s.student_id: s for s in got}
            split_ids = split_students(list(by_id), labs)
            split = {
                lab: [[by_id[s] for s in wave] for wave in waves]
                for lab, waves in split_ids.items()
            }
            waves = max(len(w) for w in split.values())
            starts = wave_starts(row, waves, zone)
            span = (starts[0], starts[-1] + timedelta(minutes=row.duration_minutes))
            for lab_id in split:
                for other, when in booked[lab_id]:
                    if _overlaps(span, when):
                        check.problems.append(f"lab {lab_id} is booked for {other} at that time")
                        break
            if check.problems:
                continue
            for lab_id in split:
                booked[lab_id].append((row.exam_id, span))
            ids = set(by_id)
            for other, other_ids, other_span in sitting:
                both = len(ids & other_ids)
                if both and _overlaps(span, other_span):
                    check.warnings.append(
                        f"{both} students are also in {other.exam_id} at an overlapping time"
                    )
            sitting.append((check, ids, span))
            check.students = len(got)
            check.labs = [LabShare(lab, sum(map(len, w)), len(w)) for lab, w in split.items()]
            check.starts = [s.isoformat() for s in starts]
            prepared[row.exam_id] = _Prepared(row, split, starts)
        for check in checks:
            if check.problems:
                check.status = RowStatus.PROBLEM
        return checks, prepared

    async def _lab_state(self, lab_id: str) -> int | str:
        labs = LabRepo(self.session)
        lab = await labs.usable(lab_id)
        if lab is None:
            return f"no lab {lab_id}"
        if await labs.active_enrollment(lab_id) is None:
            return f"lab {lab_id}'s master is not enrolled"
        return lab.capacity

    # ---- apply ------------------------------------------------------------------------------

    async def apply(self, plan_id: uuid.UUID, keys: PrivateKeyBundle, actor: str) -> dict[str, Any]:
        """Create and build every ready exam (only if no row has a problem). Exams that exist
        are skipped, so applying again after a failure is safe. Nothing is published."""
        plan = await self.get(plan_id)
        rows = await asyncio.to_thread(parse_plan, plan.data, self.settings.import_limits)
        checks, prepared = await self._check(rows)
        report = _report(checks, self.source)
        if report["problems"]:
            async with self.session.begin():
                stored = await self.session.get(t.ExamPlan, plan_id)
                if stored is not None:
                    stored.check_report, stored.checked_at = report, datetime.now(UTC)
            raise EngineError("the plan has problems: fix them and upload it again")

        outcomes: list[dict[str, Any]] = []
        controller = ExamController(self.session, self.settings)
        for check in checks:
            item = prepared.get(check.exam_id)
            if item is None:
                outcomes.append({"exam_id": check.exam_id, "outcome": "skipped"})
                continue
            outcomes.append(await self._create_one(controller, item, keys, actor))
        made = {o["exam_id"] for o in outcomes if o["outcome"] == "built" or o.get("left_as_draft")}
        for check in checks:  # they exist now: the stored check must not offer them again
            if check.exam_id in made:
                check.status = RowStatus.EXISTS
        report = _report(checks, self.source)
        result = {
            "applied_at": datetime.now(UTC).isoformat(),
            "exams": outcomes,
            "created": sum(o["outcome"] == "built" for o in outcomes),
            "failed": sum(o["outcome"] == "failed" for o in outcomes),
        }
        async with self.session.begin():
            stored = await self.session.get(t.ExamPlan, plan_id)
            if stored is not None:
                stored.check_report, stored.checked_at = report, datetime.now(UTC)
                stored.apply_report, stored.applied_at = result, datetime.now(UTC)
            await AuditRepo(self.session).record(
                actor,
                AuditAction.EXAM_PLAN_APPLIED,
                plan_id=str(plan_id),
                created=[o["exam_id"] for o in outcomes if o["outcome"] == "built"],
                failed=[o["exam_id"] for o in outcomes if o["outcome"] == "failed"],
            )
        return result

    async def _create_one(
        self, controller: "ExamController", item: _Prepared, keys: PrivateKeyBundle, actor: str
    ) -> dict[str, Any]:
        row, zone = item.plan, self.settings.zone
        stage = "create"
        try:
            valid_from, valid_until = exam_window(row, item.starts, zone)
            await controller.create(
                exam_id=row.exam_id,
                subject_code=row.subject,
                recipe_name=row.recipe,
                title=row.title,
                duration_seconds=row.duration_minutes * 60,
                valid_from=valid_from,
                valid_until=valid_until,
                lab_ids=list(item.split),
                actor=actor,
            )
            stage = "roster"
            for lab_id, waves in item.split.items():
                roster = [
                    RosterRow(s.student_id, s.name, number, s.password)
                    for number, wave in enumerate(waves, start=1)
                    for s in wave
                ]
                starts = {n: item.starts[n - 1] for n in range(1, len(waves) + 1)}
                await controller.set_roster(
                    row.exam_id, lab_id, roster, actor, starts=starts, source="exam engine"
                )
            stage = "build"
            built = await controller.build_packages(row.exam_id, keys, actor)
        except (ExamError, ValueError) as exc:
            await self.session.rollback()
            problems = exc.problems if isinstance(exc, ExamError) else [str(exc)]
            return {
                "exam_id": row.exam_id,
                "outcome": "failed",
                "stage": stage,
                "problems": problems,
                "left_as_draft": stage != "create",
            }
        return {
            "exam_id": row.exam_id,
            "outcome": "built",
            "packages": len(built.labs),
            "warnings": [i.message for b in built.labs for i in b.warnings]
            + built.overlap_warnings,
        }

    # ---- the schedule -----------------------------------------------------------------------

    async def schedule_xlsx(self, plan_id: uuid.UUID) -> tuple[str, bytes]:
        """Who sits where and when, for the plan's exams that exist: one sheet of waves (lab,
        start, end, how many) and one of students. No passwords or wave codes."""
        plan = await self.get(plan_id)
        rows = await asyncio.to_thread(parse_plan, plan.data, self.settings.import_limits)
        zone = self.settings.zone
        exams, labs_repo = ExamRepo(self.session), LabRepo(self.session)
        wave_rows: list[list[Any]] = []
        student_rows: list[list[Any]] = []
        for row in rows:
            exam = await exams.get(row.exam_id)
            if exam is None:
                continue
            end_after = timedelta(seconds=exam.duration_seconds)
            for lab_id in await exams.lab_ids(row.exam_id):
                lab = await labs_repo.get(lab_id)
                where = [lab_id, lab.name if lab else "", lab.location if lab else ""]
                roster = await exams.roster(row.exam_id, lab_id)
                for wave in await exams.waves(row.exam_id, lab_id):
                    start = wave.scheduled_start.astimezone(zone) if wave.scheduled_start else None
                    when = [
                        start.strftime("%Y-%m-%d") if start else "",
                        start.strftime("%H:%M") if start else "",
                        (start + end_after).strftime("%H:%M") if start else "",
                    ]
                    people = [r for r in roster if r.wave == wave.number]
                    wave_rows.append([exam.id, exam.title, wave.number, *when, *where, len(people)])
                    student_rows.extend(
                        [exam.id, exam.title, wave.number, *when[:2], *where, r.student_id, r.name]
                        for r in people
                    )
        await end_read(self.session)
        data = await asyncio.to_thread(_schedule_workbook, wave_rows, student_rows)
        return f"schedule-{plan.uploaded_at:%Y%m%d-%H%M}.xlsx", data


SCHEDULE_FORMAT_VERSION = 1
_WAVE_HEADERS = (
    "exam_id",
    "title",
    "wave",
    "date",
    "start",
    "end",
    "lab",
    "lab_name",
    "location",
    "students",
)
_STUDENT_HEADERS = (
    "exam_id",
    "title",
    "wave",
    "date",
    "start",
    "lab",
    "lab_name",
    "location",
    "student_id",
    "name",
)


def _schedule_workbook(waves: list[list[Any]], students: list[list[Any]]) -> bytes:
    wb = Workbook()
    for ws, headers, rows in (
        (wb.active, _WAVE_HEADERS, sorted(waves, key=lambda r: (r[3], r[4], r[0], r[6]))),
        (
            wb.create_sheet(),
            _STUDENT_HEADERS,
            sorted(students, key=lambda r: (r[3], r[4], r[0], r[5], r[8])),
        ),
    ):
        ws.title = "Waves" if headers is _WAVE_HEADERS else "Students"
        ws.append(list(headers))
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for values in rows:
            ws.append(values)
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.data_type = "s"  # text from people is never a formula
        ws.freeze_panes = "A2"
        for i in range(1, len(headers) + 1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = 16
    meta = wb.create_sheet(META_SHEET)
    meta.append(["format_version", SCHEDULE_FORMAT_VERSION])
    meta.append(["kind", "exam_schedule"])
    meta.sheet_state = "hidden"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _report(checks: list[RowCheck], source: RosterSource | None) -> dict[str, Any]:
    return {
        "source": source.kind.value if source is not None else "none",
        "rows": [asdict(c) for c in checks],
        "ready": sum(c.status is RowStatus.READY for c in checks),
        "exists": sum(c.status is RowStatus.EXISTS for c in checks),
        "problems": sum(c.status is RowStatus.PROBLEM for c in checks),
    }
