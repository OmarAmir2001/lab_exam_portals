"""Exams: labs, rosters with waves, wave codes, building and publishing sealed packages."""

import asyncio
import csv
import hashlib
import io
import itertools
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from exam_core.enums import ImageMediaType
from exam_core.keys import PrivateKeyBundle
from exam_core.limits import ImportLimits
from exam_core.package import (
    ImageData,
    PackageMeta,
    PackagePool,
    PackageWaveMeta,
    RosterEntry,
    peek_header,
    seal_package,
)
from exam_core.recipe import PoolError, PoolIssue, PoolPlan, Recipe, build_pool, pool_overlap
from exam_core.spreadsheet.parser import check_xlsx_container
from exam_core.student_auth import (
    MAX_PASSWORD_CHARS,
    PasswordKind,
    generate_exam_password,
    hash_exam_password,
)
from exam_core.text import TextError, clean_text
from exam_core.wavecode import generate_wave_code
from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.banks import public_question
from distributor.controllers.labs import enrollment_keys
from distributor.controllers.marks import csv_safe
from distributor.controllers.roster_template import is_example_student
from distributor.enums import AuditAction, ExamStatus, RecipeStatus
from distributor.models import tables as t
from distributor.models.repositories import (
    AuditRepo,
    ExamRepo,
    ImageRepo,
    LabRepo,
    PackageRepo,
    QuestionRepo,
    RecipeRepo,
    SubjectRepo,
    end_read,
)
from distributor.settings import Settings

STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
EXAM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ROSTER_COLUMNS = ("student_id", "name", "wave", "password")
PASSWORD_CSV_COLUMNS = ("student_id", "name", "lab", "wave", "exam_password")
PROVIDED_PASSWORD_NOTE = "(the student's password from the roster source)"  # noqa: S105 (a note)
NO_PASSWORD_NOTE = "(none yet: build the packages)"  # noqa: S105 (a note)
MAX_ROSTER_ROWS = 2000
NAME_MAX_CHARS = 200
HIGH_OVERLAP = 0.8


class ExamError(ValueError):
    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


# ---- roster file ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RosterRow:
    student_id: str
    name: str
    wave: int | None
    password: str | None = None  # provided by the roster source; None: Momtahan generates one


def parse_roster(xlsx: bytes, limits: ImportLimits) -> list[RosterRow]:
    """Header row: student_id, name, wave (wave optional). Reports every bad row at once.
    The file gets the same container checks as a question file before it is opened."""
    problem = check_xlsx_container(xlsx, limits)
    if problem is not None:
        raise ExamError([problem.message])
    try:
        wb = load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    except Exception as exc:  # corrupt files raise many types; this is the file boundary
        raise ExamError(["the roster is not a readable .xlsx file"]) from exc
    try:
        rows = wb.worksheets[0].iter_rows(values_only=True)
        header = [str(c).strip().lower() if c is not None else "" for c in next(rows, ())]
        if not {"student_id", "name"} <= set(header):
            raise ExamError(["the first row must have the headers student_id, name (and wave)"])
        index = {name: header.index(name) for name in ROSTER_COLUMNS if name in header}
        problems: list[str] = []
        parsed: list[RosterRow] = []
        seen: set[str] = set()
        data_rows = 0
        for number, cells in enumerate(rows, start=2):
            values = {k: cells[i] if i < len(cells) else None for k, i in index.items()}
            if all(v is None or str(v).strip() == "" for v in values.values()):
                continue
            data_rows += 1
            if data_rows > MAX_ROSTER_ROWS:
                problems.append(f"more than {MAX_ROSTER_ROWS} students")
                break
            row = _roster_row(number, values, problems)
            if row is None:
                continue
            if is_example_student(row.student_id, row.name, row.wave, row.password):
                problems.append(
                    f"row {number}: this is the template's example ({row.student_id}): write your "
                    "student over it, or delete the row"
                )
                continue
            if row.student_id in seen:
                problems.append(f"row {number}: student {row.student_id} is listed twice")
                continue
            seen.add(row.student_id)
            parsed.append(row)
    finally:
        wb.close()
    if problems:
        raise ExamError(problems)
    if not parsed:
        raise ExamError(["the roster has no students"])
    return parsed


def _roster_row(number: int, values: dict[str, Any], problems: list[str]) -> RosterRow | None:
    raw_id = values.get("student_id")
    if isinstance(raw_id, float) and raw_id.is_integer():
        raw_id = int(raw_id)
    student_id = str(raw_id).strip() if raw_id is not None else ""
    if not STUDENT_ID_RE.fullmatch(student_id):
        problems.append(f"row {number}: student_id must be letters, digits, - or _")
        return None
    try:
        name = clean_text(str(values.get("name") or ""), NAME_MAX_CHARS)
    except TextError as exc:
        problems.append(f"row {number}: name {exc}")
        return None
    if not name:
        problems.append(f"row {number}: name is required")
        return None
    wave_raw = values.get("wave")
    wave: int | None = None
    if wave_raw is not None and str(wave_raw).strip():
        try:
            wave = int(float(str(wave_raw).strip()))
        except ValueError:
            wave = 0
        if wave < 1:
            problems.append(f"row {number}: wave must be a whole number from 1")
            return None
    raw_password = values.get("password")
    if isinstance(raw_password, float) and raw_password.is_integer():
        raw_password = int(raw_password)
    password = str(raw_password).strip() if raw_password is not None else ""
    if len(password) > MAX_PASSWORD_CHARS:
        problems.append(f"row {number}: password is longer than {MAX_PASSWORD_CHARS} characters")
        return None
    return RosterRow(student_id, name, wave, password or None)


class RosterChoice(StrEnum):
    """Who sits a re-run."""

    SAME = "same"  # everyone on the original roster, in their waves
    MISSED = "missed"  # those the results show as absent or never started
    NEW = "new"  # nobody yet: import a roster


MISSED_STATUSES = frozenset({"absent", "checked_in"})


def _check_new_exam(exam_id: str, valid_from: datetime, valid_until: datetime) -> None:
    if not EXAM_ID_RE.fullmatch(exam_id):
        raise ExamError(["exam IDs are letters, digits, '-' or '_' (e.g. cs101-midterm)"])
    if valid_until <= valid_from:
        raise ExamError(["the end of the window must be after its start"])


Credentials = dict[str, tuple[str, str | None]]  # student_id -> (password hash, generated plain)


def roster_credentials(
    students: Sequence[tuple[str, str | None]], keep: Credentials | None = None
) -> Credentials:
    """(student_id, provided password or None) -> hash and, for generated ones, the password.

    A provided password is only hashed. A student without one keeps the password generated for
    them before (`keep`), so slips already printed stay valid; otherwise a new one is generated.
    CPU-heavy (Argon2id): call it in a worker thread."""
    keep = keep or {}
    out: Credentials = {}
    for student_id, provided in students:
        if provided:
            out[student_id] = (hash_exam_password(provided, PasswordKind.PROVIDED), None)
        elif keep.get(student_id, ("", None))[1]:
            out[student_id] = keep[student_id]
        else:
            plain = generate_exam_password()
            out[student_id] = (hash_exam_password(plain, PasswordKind.GENERATED), plain)
    return out


def assign_waves(rows: Sequence[RosterRow], seat_count: int) -> list[tuple[str, str, int]]:
    """Use the file's waves if given; otherwise fill seats wave by wave, by student ID."""
    with_wave = [r for r in rows if r.wave is not None]
    if with_wave and len(with_wave) != len(rows):
        raise ExamError(["give a wave for every student, or for none"])
    if with_wave:
        sizes: dict[int, int] = {}
        for r in rows:
            sizes[r.wave] = sizes.get(r.wave, 0) + 1  # type: ignore[index]
        too_big = [w for w, n in sizes.items() if n > seat_count]
        if too_big:
            raise ExamError(
                [
                    f"wave {w} has more students than the lab's {seat_count} working PCs"
                    for w in sorted(too_big)
                ]
            )
        return [(r.student_id, r.name, r.wave) for r in rows]  # type: ignore[misc]
    ordered = sorted(rows, key=lambda r: r.student_id)
    return [(r.student_id, r.name, i // seat_count + 1) for i, r in enumerate(ordered)]


# ---- building --------------------------------------------------------------------------------


@dataclass
class LabBuild:
    lab_id: str
    package_id: str
    questions: int
    students: int
    waves: int
    warnings: list[PoolIssue] = field(default_factory=list)


@dataclass
class BuildReport:
    labs: list[LabBuild]
    overlap_warnings: list[str]


class ExamController:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def create(
        self,
        *,
        exam_id: str,
        subject_code: str,
        recipe_name: str,
        title: str,
        duration_seconds: int,
        valid_from: datetime,
        valid_until: datetime,
        lab_ids: Sequence[str],
        actor: str = "cli",
    ) -> None:
        _check_new_exam(exam_id, valid_from, valid_until)
        if not lab_ids:
            raise ExamError(["choose at least one lab"])
        async with self.session.begin():
            subject = await SubjectRepo(self.session).by_code(subject_code)
            if subject is None:
                raise ExamError([f"no subject {subject_code!r}"])
            recipe = await RecipeRepo(self.session).by_name(subject.id, recipe_name)
            if recipe is None or recipe.status is not RecipeStatus.APPROVED:
                raise ExamError([f"no approved recipe {recipe_name!r} for {subject_code}"])
            exams = ExamRepo(self.session)
            if await exams.get(exam_id) is not None:
                raise ExamError([f"exam {exam_id!r} already exists"])
            await exams.create(
                id=exam_id,
                subject_id=subject.id,
                recipe_id=recipe.id,
                title=title,
                duration_seconds=duration_seconds,
                valid_from=valid_from,
                valid_until=valid_until,
                status=ExamStatus.DRAFT,
            )
            for lab_id in lab_ids:
                if await LabRepo(self.session).usable(lab_id) is None:
                    raise ExamError([f"no lab {lab_id!r}"])
                await exams.add_lab(exam_id, lab_id)
            await AuditRepo(self.session).record(
                actor,
                AuditAction.EXAM_CREATED,
                exam_id=exam_id,
                subject=subject_code,
                recipe=recipe_name,
                labs=list(lab_ids),
            )

    async def rerun_counts(self, source_id: str) -> dict[str, int | None]:
        """For the "Run again" form: students on the roster, and those the results show missed
        it (None: no results yet, so it isn't known)."""
        exams = ExamRepo(self.session)
        roster = await exams.full_roster(source_id)
        missed = await self._missed(source_id)
        await end_read(self.session)
        return {"same": len(roster), "missed": None if missed is None else len(missed)}

    async def _missed(self, source_id: str) -> set[str] | None:
        files = (
            await self.session.scalars(
                select(t.ResultsFile).where(t.ResultsFile.exam_id == source_id)
            )
        ).all()
        if not files:
            return None
        return {
            s["student_id"]
            for f in files
            for s in f.payload.get("students", [])
            if s.get("status") in MISSED_STATUSES
        }

    async def create_rerun(
        self,
        source_id: str,
        *,
        exam_id: str,
        title: str,
        valid_from: datetime,
        valid_until: datetime,
        roster: RosterChoice,
        avoid_previous: bool,
        actor: str,
    ) -> int:
        """A new exam from a published one: same subject, recipe, duration and labs; a fresh draw
        and new wave codes. Returns the number of students put on its roster."""
        _check_new_exam(exam_id, valid_from, valid_until)
        async with self.session.begin():
            exams = ExamRepo(self.session)
            source = await exams.get(source_id)
            if source is None:
                raise ExamError([f"no exam {source_id!r}"])
            if source.published_at is None:
                raise ExamError(["only an exam that was published can run again; edit this one"])
            if await exams.get(exam_id) is not None:
                raise ExamError([f"exam {exam_id!r} already exists"])

            by_lab: dict[str, list[tuple[str, str, int | None]]] = {}
            provided: dict[str, str] = {}  # student -> provided password hash (copied as is)
            if roster is not RosterChoice.NEW:
                keep = None
                if roster is RosterChoice.MISSED:
                    keep = await self._missed(source_id)
                    if keep is None:
                        raise ExamError(
                            ["no results have arrived yet, so it isn't known who missed it"]
                        )
                    if not keep:
                        raise ExamError(["nobody missed it: everyone in the results sat the exam"])
                for entry in await exams.full_roster(source_id):
                    if keep is None or entry.student_id in keep:
                        wave = entry.wave if roster is RosterChoice.SAME else None
                        by_lab.setdefault(entry.lab_id, []).append(
                            (entry.student_id, entry.name, wave)
                        )
                        if entry.password_hash and entry.exam_password is None:
                            provided[entry.student_id] = entry.password_hash
            labs = (
                sorted(by_lab) if roster is RosterChoice.MISSED else await exams.lab_ids(source_id)
            )

            await exams.create(
                id=exam_id,
                subject_id=source.subject_id,
                recipe_id=source.recipe_id,
                title=title.strip() or source.title,
                duration_seconds=source.duration_seconds,
                valid_from=valid_from,
                valid_until=valid_until,
                status=ExamStatus.DRAFT,
                rerun_of=source_id,
                avoid_previous_questions=avoid_previous,
            )
            students = 0
            for lab_id in labs:
                lab = await LabRepo(self.session).usable(lab_id)
                if lab is None:
                    raise ExamError([f"lab {lab_id!r} was removed; restore it first (Labs page)"])
                await exams.add_lab(exam_id, lab_id)
                rows = by_lab.get(lab_id, [])
                if not rows:
                    continue
                entries = assign_waves([RosterRow(*row) for row in rows], lab.capacity)
                numbers = sorted({w for _, _, w in entries})
                # a new exam: new generated passwords; provided ones (hashes) carry over
                fresh = await asyncio.to_thread(
                    roster_credentials,
                    [(sid, None) for sid, _, _ in entries if sid not in provided],
                )
                credentials = {
                    sid: (provided[sid], None) for sid, _, _ in entries if sid in provided
                }
                await exams.replace_roster(
                    exam_id,
                    lab_id,
                    [(n, generate_wave_code()) for n in numbers],
                    entries,
                    credentials | fresh,
                )
                students += len(entries)
            await AuditRepo(self.session).record(
                actor,
                AuditAction.EXAM_CREATED,
                exam_id=exam_id,
                rerun_of=source_id,
                roster=roster.value,
                students=students,
                labs=labs,
                avoid_previous_questions=avoid_previous,
            )
        return students

    async def set_avoid_previous(self, exam_id: str, avoid: bool, actor: str) -> None:
        async with self.session.begin():
            exams = ExamRepo(self.session)
            exam = await exams.get(exam_id, lock=True)
            if exam is None:
                raise ExamError([f"no exam {exam_id!r}"])
            if exam.rerun_of is None:
                raise ExamError(["only a re-run can leave out the original's questions"])
            if exam.published_at is not None:
                raise ExamError(["the exam was published: its packages are final"])
            await self._check_changeable(exam)
            if exam.avoid_previous_questions is avoid:
                return
            exam.avoid_previous_questions = avoid
            if exam.status is ExamStatus.BUILT:
                exam.status = ExamStatus.DRAFT  # packages must be built again
            await AuditRepo(self.session).record(
                actor, AuditAction.EXAM_UPDATED, exam_id=exam_id, avoid_previous_questions=avoid
            )

    async def add_lab(self, exam_id: str, lab_id: str, actor: str) -> None:
        """Add a lab before the exam is first published. Safe to repeat."""
        async with self.session.begin():
            exams = ExamRepo(self.session)
            exam = await self._exam_for_lab_change(exams, exam_id)
            if await LabRepo(self.session).usable(lab_id) is None:
                raise ExamError([f"no lab {lab_id!r}"])
            if lab_id in await exams.lab_ids(exam_id):
                return  # already there: nothing to do
            await exams.add_lab(exam_id, lab_id)
            exam.status = ExamStatus.DRAFT  # every lab needs a package: build again
            await AuditRepo(self.session).record(
                actor, AuditAction.EXAM_LAB_ADDED, exam_id=exam_id, lab=lab_id
            )

    async def remove_lab(
        self, exam_id: str, lab_id: str, actor: str, *, confirmed: bool = True
    ) -> int:
        """Remove a lab (and its roster, waves, wave codes and package) before the exam is first
        published. Returns how many students were on its roster."""
        async with self.session.begin():
            exams = ExamRepo(self.session)
            exam = await self._exam_for_lab_change(exams, exam_id)
            labs = await exams.lab_ids(exam_id)
            if lab_id not in labs:
                raise ExamError([f"lab {lab_id!r} is not part of exam {exam_id!r}"])
            if len(labs) == 1:
                raise ExamError(["an exam needs at least one lab: add another lab first"])
            students = len(await exams.roster(exam_id, lab_id))
            if students and not confirmed:
                raise ExamError(
                    [
                        f"tick the box to confirm: {lab_id}'s roster ({students} students) "
                        "is removed too"
                    ]
                )
            await exams.remove_lab(exam_id, lab_id)
            if exam.status is ExamStatus.BUILT:
                exam.status = ExamStatus.DRAFT  # the remaining packages no longer match
            await AuditRepo(self.session).record(
                actor, AuditAction.EXAM_LAB_REMOVED, exam_id=exam_id, lab=lab_id, students=students
            )
        return students

    async def _exam_for_lab_change(self, exams: ExamRepo, exam_id: str) -> t.Exam:
        exam = await exams.get(exam_id, lock=True)
        if exam is None:
            raise ExamError([f"no exam {exam_id!r}"])
        if exam.published_at is not None:
            raise ExamError(
                ["the exam was published, so labs may hold it: its labs can't change any more"]
            )
        await self._check_changeable(exam)
        return exam

    async def import_roster(self, exam_id: str, lab_id: str, xlsx: bytes, actor: str) -> int:
        rows = await asyncio.to_thread(parse_roster, xlsx, self.settings.import_limits)
        return await self.set_roster(exam_id, lab_id, rows, actor)

    async def set_roster(
        self,
        exam_id: str,
        lab_id: str,
        rows: Sequence[RosterRow],
        actor: str,
        *,
        starts: dict[int, datetime] | None = None,
        source: str = "file",
    ) -> int:
        """Replace a lab's roster (from a file or the exam engine). Students keep passwords and
        waves keep codes already handed out; `starts` sets the waves' times."""
        keep = await ExamRepo(self.session).credentials(exam_id, lab_id)
        await end_read(self.session)
        credentials = await asyncio.to_thread(
            roster_credentials, [(r.student_id, r.password) for r in rows], keep
        )
        async with self.session.begin():
            exams = ExamRepo(self.session)
            exam = await exams.get(exam_id, lock=True)
            if exam is None or lab_id not in await exams.lab_ids(exam_id):
                raise ExamError([f"lab {lab_id!r} is not part of exam {exam_id!r}"])
            if exam.status is ExamStatus.PUBLISHED:
                raise ExamError(["the exam is published; rebuild is needed to change rosters"])
            await self._check_changeable(exam)
            lab = await LabRepo(self.session).get(lab_id)
            if lab is None:  # cannot happen: exam_labs has a foreign key to labs
                raise ExamError([f"no lab {lab_id!r}"])
            entries = assign_waves(rows, lab.capacity)
            clash = await exams.students_in_other_labs(exam_id, lab_id, [e[0] for e in entries])
            if clash:
                raise ExamError([f"already in another lab's roster: {', '.join(sorted(clash))}"])
            wave_numbers = sorted({w for _, _, w in entries})
            await exams.replace_roster(
                exam_id,
                lab_id,
                [(n, generate_wave_code()) for n in wave_numbers],
                entries,
                credentials,
                starts,
            )
            exam.status = ExamStatus.DRAFT  # packages must be rebuilt
            await AuditRepo(self.session).record(
                actor,
                AuditAction.ROSTER_IMPORTED,
                exam_id=exam_id,
                lab_id=lab_id,
                students=len(entries),
                waves=len(wave_numbers),
                source=source,
            )
        return len(entries)

    async def build_packages(
        self, exam_id: str, distributor_keys: PrivateKeyBundle, actor: str
    ) -> BuildReport:
        """One sealed package per lab, each with its own pool. Fails before sealing anything if
        any lab is not ready or the bank cannot fill the recipe."""
        await self._ensure_passwords(exam_id)
        exams, labs = ExamRepo(self.session), LabRepo(self.session)
        exam = await exams.get(exam_id)
        if exam is None:
            raise ExamError([f"no exam {exam_id!r}"])
        await self._check_changeable(exam)
        recipe_row = await self.session.get(t.Recipe, exam.recipe_id)
        subject = await self.session.get(t.Subject, exam.subject_id)
        if recipe_row is None or subject is None:  # cannot happen: foreign keys
            raise ExamError(["the exam's recipe or subject is missing"])
        recipe = Recipe.model_validate(recipe_row.rules)
        bank = [
            public_question(q) for q in await QuestionRepo(self.session).current_bank(subject.id)
        ]
        avoiding = exam.avoid_previous_questions and exam.rerun_of is not None
        if avoiding:  # a re-run: leave out every question the original exam used
            used = await exams.question_ids_used(exam.rerun_of)  # type: ignore[arg-type]
            bank = [q for q in bank if q.id not in used]

        problems: list[str] = []
        inputs = []
        for lab_id in await exams.lab_ids(exam_id):
            enrollment = await labs.active_enrollment(lab_id)
            waves = await exams.waves(exam_id, lab_id)
            roster = await exams.roster(exam_id, lab_id)
            if enrollment is None:
                problems.append(f"lab {lab_id} is not enrolled")
            if not waves or not roster:
                problems.append(f"lab {lab_id} has no roster")
            inputs.append((lab_id, enrollment, waves, roster))
        if not inputs:
            problems.append("the exam has no labs")
        await end_read(self.session)
        if problems:
            raise ExamError(problems)

        rng = random.SystemRandom()
        plans: dict[str, PoolPlan] = {}
        for lab_id, *_ in inputs:
            try:
                plans[lab_id] = build_pool(
                    recipe, bank, pool_factor=self.settings.POOL_FACTOR, rng=rng
                )
            except PoolError as exc:
                problems = [i.message for i in exc.issues]
                if avoiding:
                    problems.append(
                        f"questions used in {exam.rerun_of} are left out of this re-run; switch "
                        'off "avoid questions used in the original" to allow them'
                    )
                raise ExamError(problems) from exc

        needed = {e.question.image for p in plans.values() for e in p.entries if e.question.image}
        images = {
            img.sha256: ImageData(media_type=ImageMediaType(img.media_type), data=img.data)
            for img in await ImageRepo(self.session).get_many(sorted(needed))
        }
        await end_read(self.session)

        sealed: list[tuple[str, bytes, LabBuild]] = []
        for lab_id, enrollment, waves, roster in inputs:
            plan = plans[lab_id]
            meta = PackageMeta(
                exam_id=exam.id,
                exam_title=exam.title,
                subject=subject.code,
                lab_id=lab_id,
                duration_seconds=exam.duration_seconds,
                recipe=recipe,
                waves=tuple(
                    PackageWaveMeta(
                        number=w.number, scheduled_start=w.scheduled_start, cutoff=w.cutoff
                    )
                    for w in waves
                ),
                roster=tuple(
                    RosterEntry(
                        student_id=r.student_id,
                        name=r.name,
                        wave=r.wave,
                        password_hash=r.password_hash,
                    )
                    for r in roster
                ),
            )
            pool = PackagePool(
                entries=tuple(plan.entries),
                images={h: images[h] for h in {e.question.image for e in plan.entries} if h},
            )
            data = await asyncio.to_thread(
                seal_package,
                meta=meta,
                pool=pool,
                lab_keys=enrollment_keys(lab_id, enrollment),
                distributor_keys=distributor_keys,
                wave_codes={w.number: w.wave_code for w in waves},
                valid_from=exam.valid_from,
                valid_until=exam.valid_until,
                kdf=self.settings.wave_kdf,
            )
            header = peek_header(data)
            sealed.append(
                (
                    lab_id,
                    data,
                    LabBuild(
                        lab_id,
                        header.package_id,
                        len(plan.entries),
                        len(roster),
                        len(waves),
                        plan.issues,
                    ),
                )
            )

        overlap = [
            f"labs {a} and {b} share {pool_overlap(plans[a], plans[b]):.0%} of their pools"
            for a, b in itertools.combinations(sorted(plans), 2)
            if pool_overlap(plans[a], plans[b]) > HIGH_OVERLAP
        ]

        async with self.session.begin():
            locked = await exams.get(exam_id, lock=True)
            if locked is None:
                raise ExamError([f"no exam {exam_id!r}"])
            packages = PackageRepo(self.session)
            for lab_id, data, build in sealed:
                await packages.supersede_current(exam_id, lab_id)
                await packages.add(
                    id=build.package_id,
                    exam_id=exam_id,
                    lab_id=lab_id,
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                    question_refs=[
                        [e.question.id, e.question.version] for e in plans[lab_id].entries
                    ],
                    issues=[i.message for i in build.warnings],
                    valid_until=exam.valid_until,
                )
            locked.status = ExamStatus.BUILT
            await AuditRepo(self.session).record(
                actor,
                AuditAction.PACKAGES_BUILT,
                exam_id=exam_id,
                packages=[b.package_id for _, _, b in sealed],
            )
        return BuildReport([b for _, _, b in sealed], overlap)

    async def publish(self, exam_id: str, actor: str) -> int:
        async with self.session.begin():
            exam = await ExamRepo(self.session).get(exam_id, lock=True)
            if exam is None:
                raise ExamError([f"no exam {exam_id!r}"])
            if exam.status is ExamStatus.PUBLISHED:
                return 0
            await self._check_changeable(exam)
            if exam.status is not ExamStatus.BUILT:
                raise ExamError(["build the packages first (the roster changed since?)"])
            count = await PackageRepo(self.session).publish_exam(exam_id)
            exam.status = ExamStatus.PUBLISHED
            exam.published_at = exam.published_at or datetime.now(UTC)  # first publish, kept
            await AuditRepo(self.session).record(
                actor, AuditAction.PACKAGES_PUBLISHED, exam_id=exam_id, packages=count
            )
        return count

    async def _check_changeable(self, exam: t.Exam) -> None:
        """Rosters, packages and publishing are frozen once an exam is archived or cancelled, or
        once any results have arrived (marks are matched to that roster and those packages)."""
        if exam.archived_at is not None:
            raise ExamError(["the exam is archived; restore it from the archive first"])
        if exam.status is ExamStatus.CANCELLED:
            raise ExamError(["the exam was cancelled; create a new exam instead"])
        results = await self.session.scalar(
            select(func.count()).where(t.ResultsFile.exam_id == exam.id)
        )
        if results:
            raise ExamError(
                ["results have arrived for this exam: its roster and packages are final"]
            )

    async def _ensure_passwords(self, exam_id: str) -> None:
        """Every student on the roster gets a password before packages are built (rosters
        imported before passwords existed get generated ones)."""
        missing = [
            r.student_id
            for r in await ExamRepo(self.session).full_roster(exam_id)
            if r.password_hash is None
        ]
        await end_read(self.session)
        if not missing:
            return
        credentials = await asyncio.to_thread(roster_credentials, [(s, None) for s in missing])
        async with self.session.begin():
            for row in await ExamRepo(self.session).full_roster(exam_id):
                if row.password_hash is None and row.student_id in credentials:
                    row.password_hash, row.exam_password = credentials[row.student_id]

    async def student_passwords_csv(self, exam_id: str, actor: str) -> tuple[str, bytes]:
        """Every student's exam password, for the coordinator to hand out (the download is
        logged). Passwords from the roster source were never stored, so they aren't in it."""
        async with self.session.begin():
            exam = await ExamRepo(self.session).get(exam_id)
            if exam is None:
                raise ExamError([f"no exam {exam_id!r}"])
            rows = await ExamRepo(self.session).full_roster(exam_id)
            await AuditRepo(self.session).record(
                actor,
                AuditAction.STUDENT_PASSWORDS_VIEWED,
                exam_id=exam_id,
                students=len(rows),
                generated=sum(r.exam_password is not None for r in rows),
            )
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(PASSWORD_CSV_COLUMNS)
        for r in sorted(rows, key=lambda r: (r.lab_id, r.wave, r.student_id)):
            if r.exam_password is not None:
                password = r.exam_password
            elif r.password_hash is not None:
                password = PROVIDED_PASSWORD_NOTE
            else:
                password = NO_PASSWORD_NOTE
            writer.writerow([r.student_id, csv_safe(r.name), r.lab_id, r.wave, password])
        return f"{exam_id}-student-passwords.csv", out.getvalue().encode("utf-8-sig")

    async def wave_codes(self, exam_id: str, actor: str) -> list[tuple[str, int, str]]:
        async with self.session.begin():
            exams = ExamRepo(self.session)
            codes = [
                (lab_id, w.number, w.wave_code)
                for lab_id in await exams.lab_ids(exam_id)
                for w in await exams.waves(exam_id, lab_id)
            ]
            await AuditRepo(self.session).record(
                actor,
                AuditAction.WAVE_CODES_VIEWED,
                exam_id=exam_id,
                at=datetime.now(UTC).isoformat(),
            )
        return codes
