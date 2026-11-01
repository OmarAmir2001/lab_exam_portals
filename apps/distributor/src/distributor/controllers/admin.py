"""The coordinator's console: people, subjects, labs, exams and the audit trail.

Thin on purpose: labs and exams go through LabController and ExamController (the same rules the
CLI uses); this module adds the account and subject management the web console needs, and the
read models for its pages. Every change is audited with the acting coordinator's username.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.exams import ExamController
from distributor.controllers.lifecycle import ExamLifecycle
from distributor.controllers.retention import RetentionController, kept_until
from distributor.enums import AuditAction, ExamStatus, UserRole
from distributor.models import tables as t
from distributor.models.repositories import (
    AuditRepo,
    ExamRepo,
    LabRepo,
    PackageRepo,
    ProctorRepo,
    RecipeRepo,
    ResultsRepo,
    SessionRepo,
    SubjectRepo,
    UserRepo,
    end_read,
)
from distributor.security import MIN_PASSWORD_LENGTH, Passwords
from distributor.settings import Settings

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")
SUBJECT_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
NAME_MAX = 200
MAX_CHAPTERS = 99


class AdminError(ValueError):
    """A refusal the coordinator can act on; the message is shown on the page."""


@dataclass(frozen=True)
class Attention:
    """Something the coordinator should act on, with where to do it."""

    text: str
    href: str
    action: str
    severity: str = "warn"  # warn | danger | info


@dataclass
class Upcoming:
    exam: t.Exam
    subject: str
    starts: datetime  # first planned wave, else the start of the exam window
    timed: bool
    labs: list[str]
    running: bool


@dataclass
class Overview:
    users: dict[str, int]
    subjects: int
    labs_total: int
    labs_enrolled: int
    exams: dict[str, int]
    results: list[t.ResultsFile]
    audit: list[t.AuditEntry]
    attention: list[Attention]
    upcoming: list[Upcoming]
    # published exams whose window is open now: (waves planned, waves whose results arrived)
    waves_now: tuple[int, int] = (0, 0)


UPCOMING_DAYS = 7


def _attention(
    active: list[tuple[t.Exam, str, str]],
    facts: dict[str, tuple[int, int, datetime | None, list[str]]],
    labs: list[tuple[t.Lab, t.LabEnrollment | None]],
    now: datetime,
) -> list[Attention]:
    """What the coordinator should do next, most urgent first."""
    items: list[Attention] = []
    for exam, _subject, _recipe in active:
        waves, received, _first, _labs = facts.get(exam.id, (0, 0, None, []))
        href = f"/admin/exams/{exam.id}"
        if exam.status is ExamStatus.PUBLISHED and exam.valid_until < now and received < waves:
            items.append(
                Attention(
                    f"{exam.title}: {waves - received} of {waves} waves have sent no results, "
                    "and the exam window has ended.",
                    href,
                    "Check results",
                    "danger",
                )
            )
        elif exam.status is ExamStatus.BUILT:
            items.append(
                Attention(
                    f"{exam.title} is built but not published: the labs can't download it yet.",
                    href,
                    "Review and publish",
                )
            )
        elif exam.status is ExamStatus.DRAFT and exam.valid_until > now:
            items.append(
                Attention(
                    f"{exam.title} is a draft: import rosters and build its packages.",
                    href,
                    "Open exam",
                    "info",
                )
            )
    for lab, enrollment in labs:
        if lab.removed_at is not None:
            continue
        if enrollment is None:
            items.append(
                Attention(
                    f"Lab {lab.id}'s master isn't enrolled: it can't download exams.",
                    "/admin/labs",
                    "Enroll it",
                )
            )
        elif lab.pcs_reported_at is None:
            items.append(
                Attention(
                    f"Lab {lab.id} hasn't reported its working PCs yet: waves are planned on "
                    f"its {lab.seat_count} planned seats.",
                    "/admin/labs",
                    "See labs",
                    "info",
                )
            )
    order = {"danger": 0, "warn": 1, "info": 2}
    return sorted(items, key=lambda i: order[i.severity])


def _upcoming(
    active: list[tuple[t.Exam, str, str]],
    facts: dict[str, tuple[int, int, datetime | None, list[str]]],
    now: datetime,
) -> list[Upcoming]:
    """Exams running now or starting in the next UPCOMING_DAYS days, soonest first."""
    horizon = now + timedelta(days=UPCOMING_DAYS)
    out = []
    for exam, subject, _recipe in active:
        if exam.status not in (ExamStatus.BUILT, ExamStatus.PUBLISHED):
            continue
        _waves, _received, first, labs = facts.get(exam.id, (0, 0, None, []))
        starts = first or exam.valid_from
        if exam.valid_until < now or starts > horizon:
            continue
        running = exam.valid_from <= now <= exam.valid_until
        out.append(Upcoming(exam, subject, starts, first is not None, labs, running))
    return sorted(out, key=lambda u: u.starts)


def waves_now_counts(
    active: list[tuple[t.Exam, str, str]],
    facts: dict[str, tuple[int, int, datetime | None, list[str]]],
    now: datetime,
) -> tuple[int, int]:
    """(planned, received) waves of the published exams whose window is open now."""
    planned = received = 0
    for exam, _subject, _recipe in active:
        if exam.status is ExamStatus.PUBLISHED and exam.valid_from <= now <= exam.valid_until:
            waves, arrived, _first, _labs = facts.get(exam.id, (0, 0, None, []))
            planned, received = planned + waves, received + arrived
    return planned, received


def parse_chapters(text: str) -> list[int]:
    """'1,2,3' or '1-4' or '1-3, 5' -> [1, 2, 3, 5]."""
    chapters: set[int] = set()
    for part in filter(None, (p.strip() for p in text.split(","))):
        match = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})|(\d{1,2})", part)
        if not match:
            raise AdminError(f"{part!r} is not a chapter number or range")
        low, high = (int(match[1]), int(match[2])) if match[1] else (int(match[3]),) * 2
        if not 1 <= low <= high <= MAX_CHAPTERS:
            raise AdminError(f"chapters run from 1 to {MAX_CHAPTERS}")
        chapters.update(range(low, high + 1))
    if not chapters:
        raise AdminError("give at least one chapter, e.g. 1-4")
    return sorted(chapters)


class AdminController:
    def __init__(self, session: AsyncSession, settings: Settings, passwords: Passwords) -> None:
        self.session = session
        self.settings = settings
        self.passwords = passwords

    # ---- overview ---------------------------------------------------------------------------

    async def overview(self) -> Overview:
        users = await UserRepo(self.session).count_by_role()
        subjects = await SubjectRepo(self.session).list_with_owners()
        labs = await LabRepo(self.session).list_all()
        exams = await ExamRepo(self.session).count_by_status()
        results = await ResultsRepo(self.session).latest(10)
        audit = await AuditRepo(self.session).latest(12)
        active = await ExamRepo(self.session).list_with_subjects()
        facts = await ExamRepo(self.session).schedule_facts([e.id for e, _, _ in active])
        await end_read(self.session)
        now = datetime.now(UTC)
        return Overview(
            users=users,
            subjects=len(subjects),
            labs_total=sum(1 for lab, _ in labs if lab.removed_at is None),
            labs_enrolled=sum(1 for _, enrollment in labs if enrollment is not None),
            exams=exams,
            results=results,
            audit=audit,
            attention=_attention(active, facts, labs, now),
            upcoming=_upcoming(active, facts, now),
            waves_now=waves_now_counts(active, facts, now),
        )

    # ---- calendar ---------------------------------------------------------------------------

    async def calendar(
        self, since: datetime, until: datetime
    ) -> tuple[list[tuple[t.ExamWave, t.Exam, bool]], list[str]]:
        """The waves in [since, until) (with whether results arrived) and every current lab."""
        waves = await ExamRepo(self.session).calendar_waves(since, until)
        labs = [
            lab.id for lab, _ in await LabRepo(self.session).list_all() if lab.removed_at is None
        ]
        await end_read(self.session)
        return waves, labs

    # ---- people -----------------------------------------------------------------------------

    async def users(self) -> list[tuple[t.User, list[str], list[str]]]:
        """Each person with their subjects and, for proctors, their labs."""
        rows = await UserRepo(self.session).list_with_subjects()
        labs = await ProctorRepo(self.session).labs_by_user()
        await end_read(self.session)
        return [(user, codes, labs.get(user.id, [])) for user, codes in rows]

    async def labs(self) -> list[tuple[t.Lab, t.LabEnrollment | None]]:
        rows = await LabRepo(self.session).list_all()
        await end_read(self.session)
        return rows

    async def _check_labs(self, lab_ids: list[str]) -> list[str]:
        clean = sorted({lab.strip() for lab in lab_ids if lab.strip()})
        for lab_id in clean:
            if await LabRepo(self.session).usable(lab_id) is None:
                raise AdminError(f"no lab {lab_id!r}")
        return clean

    async def set_proctor_labs(self, actor: str, user_id: uuid.UUID, lab_ids: list[str]) -> None:
        """Which labs' proctor screens this proctor may sign in to (each lab learns on its next
        sync)."""
        async with self.session.begin():
            user = await UserRepo(self.session).by_id(user_id)
            if user is None or user.role is not UserRole.PROCTOR:
                raise AdminError("only proctors are assigned to labs")
            labs = await self._check_labs(lab_ids)
            if not labs:
                raise AdminError("tick at least one lab (or remove the proctor's access)")
            await ProctorRepo(self.session).set_labs(user_id, labs)
            await AuditRepo(self.session).record(
                actor, AuditAction.USER_UPDATED, username=user.username, labs=labs
            )

    async def create_user(
        self,
        actor: str,
        username: str,
        display_name: str,
        role: UserRole,
        password: str,
        lab_ids: list[str] | None = None,
    ) -> t.User:
        username = username.strip().lower()
        display_name = display_name.strip()
        if not USERNAME_RE.fullmatch(username):
            raise AdminError("usernames are 2-63 lower-case letters, digits, '.', '_' or '-'")
        if not display_name or len(display_name) > NAME_MAX:
            raise AdminError("give the person's name")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise AdminError(f"the first password needs at least {MIN_PASSWORD_LENGTH} characters")
        password_hash = await self.passwords.hash(password)
        async with self.session.begin():
            users = UserRepo(self.session)
            if await users.by_username(username):
                raise AdminError(f"the username {username!r} is taken")
            labs = await self._check_labs(lab_ids or []) if role is UserRole.PROCTOR else []
            if role is UserRole.PROCTOR and not labs:
                raise AdminError("tick the labs this proctor works in")
            user = await users.create(username, display_name, password_hash, role)
            if labs:
                await ProctorRepo(self.session).set_labs(user.id, labs)
            await AuditRepo(self.session).record(
                actor, AuditAction.USER_CREATED, username=username, role=role.value, labs=labs
            )
        return user

    async def set_active(
        self, actor_id: uuid.UUID, actor: str, user_id: uuid.UUID, active: bool
    ) -> None:
        if user_id == actor_id and not active:
            raise AdminError("you cannot deactivate your own account")
        async with self.session.begin():
            user = await UserRepo(self.session).by_id(user_id)
            if user is None:
                raise AdminError("no such user")
            user.is_active = active
            removed: list[str] = []
            if not active:  # remove access: signed out everywhere, off every subject
                await SessionRepo(self.session).delete_for_user(user_id)
                removed = await SubjectRepo(self.session).remove_all_owned_by(user_id)
            await AuditRepo(self.session).record(
                actor,
                AuditAction.USER_UPDATED,
                username=user.username,
                active=active,
                subjects_removed=removed,
            )

    async def reset_password(self, actor: str, user_id: uuid.UUID, password: str) -> None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise AdminError(f"passwords need at least {MIN_PASSWORD_LENGTH} characters")
        password_hash = await self.passwords.hash(password)
        async with self.session.begin():
            user = await UserRepo(self.session).by_id(user_id)
            if user is None:
                raise AdminError("no such user")
            user.password_hash = password_hash
            await SessionRepo(self.session).delete_for_user(user_id)  # sign out everywhere
            await AuditRepo(self.session).record(
                actor, AuditAction.PASSWORD_CHANGED, username=user.username, by_admin=True
            )

    async def change_own_password(self, user: t.User, current: str, new: str) -> None:
        if len(new) < MIN_PASSWORD_LENGTH:
            raise AdminError(f"the new password needs at least {MIN_PASSWORD_LENGTH} characters")
        if new == current:
            raise AdminError("choose a password different from the current one")
        if not await self.passwords.verify(user.password_hash, current):
            raise AdminError("the current password is wrong")
        password_hash = await self.passwords.hash(new)
        async with self.session.begin():
            row = await UserRepo(self.session).by_id(user.id)
            if row is None:
                raise AdminError("no such user")
            row.password_hash = password_hash
            await AuditRepo(self.session).record(
                user.username, AuditAction.PASSWORD_CHANGED, username=user.username, by_admin=False
            )

    # ---- subjects -----------------------------------------------------------------------------

    async def subjects(self) -> list[tuple[t.Subject, list[t.User], int]]:
        rows = await SubjectRepo(self.session).list_with_owners()
        await end_read(self.session)
        return rows

    async def create_subject(self, actor: str, code: str, title: str, chapters: str) -> None:
        code, title = code.strip(), title.strip()
        if not SUBJECT_CODE_RE.fullmatch(code):
            raise AdminError("subject codes are letters, digits, '-' or '_' (e.g. CS101)")
        if not title or len(title) > NAME_MAX:
            raise AdminError("give the subject's title")
        numbers = parse_chapters(chapters)
        async with self.session.begin():
            subjects = SubjectRepo(self.session)
            if await subjects.by_code(code):
                raise AdminError(f"the subject {code} already exists")
            await subjects.create(code, title, numbers)
            await AuditRepo(self.session).record(
                actor, AuditAction.SUBJECT_CREATED, subject=code, chapters=numbers
            )

    async def set_owner(self, actor: str, code: str, username: str, owner: bool) -> None:
        async with self.session.begin():
            subject = await SubjectRepo(self.session).by_code(code)
            user = await UserRepo(self.session).by_username(username.strip())
            if subject is None or user is None:
                raise AdminError("unknown subject or user")
            if owner:
                await SubjectRepo(self.session).add_owner(subject.id, user.id)
                action = AuditAction.SUBJECT_OWNER_ADDED
            else:
                await SubjectRepo(self.session).remove_owner(subject.id, user.id)
                action = AuditAction.SUBJECT_OWNER_REMOVED
            await AuditRepo(self.session).record(
                actor, action, subject=code, username=user.username
            )

    # ---- read models for labs and exams -------------------------------------------------------

    async def exam_form_choices(self) -> dict[str, Any]:
        subjects = await SubjectRepo(self.session).list_with_owners()
        recipes = {
            s.code: [
                r.name
                for r in await RecipeRepo(self.session).list_for_subject(s.id)
                if r.status.value == "approved"
            ]
            for s, _, _ in subjects
        }
        labs = [row for row in await LabRepo(self.session).list_all() if row[0].removed_at is None]
        await end_read(self.session)
        return {"subjects": [s for s, _, _ in subjects], "recipes": recipes, "labs": labs}

    async def exams(self, *, archived: bool = False) -> list[tuple[t.Exam, str, str]]:
        rows = await ExamRepo(self.session).list_with_subjects(archived=archived)
        await end_read(self.session)
        return rows

    async def exam_detail(self, exam_id: str) -> dict[str, Any]:
        exams = ExamRepo(self.session)
        exam = await exams.get(exam_id)
        if exam is None:
            raise AdminError("no such exam")
        subject = await self.session.get(t.Subject, exam.subject_id)
        recipe = await self.session.get(t.Recipe, exam.recipe_id)
        labs = await exams.lab_summaries(exam_id)
        packages = {p.lab_id: p for p in await PackageRepo(self.session).current_for_exam(exam_id)}
        enrolled = {
            lab_id: await LabRepo(self.session).active_enrollment(lab_id) is not None
            for lab_id, _, _ in labs
        }
        results = await ResultsRepo(self.session).for_exam(exam_id)
        impact = await ExamLifecycle(self.session).impact_of(exam)
        retention = await RetentionController(self.session).read_policy()
        source = await exams.get(exam.rerun_of) if exam.rerun_of else None
        in_exam = {lab_id for lab_id, _, _ in labs}
        other_labs = [
            lab
            for lab, _ in await LabRepo(self.session).list_all()
            if lab.id not in in_exam and lab.removed_at is None
        ]
        await end_read(self.session)
        return {
            "exam": exam,
            "impact": impact,
            "retention": retention,
            "other_labs": other_labs,
            "kept_until": kept_until(exam, retention),
            "now_utc": datetime.now(UTC),
            "subject": subject,
            "recipe": recipe,
            "labs": [
                {
                    "lab_id": lab_id,
                    "students": students,
                    "waves": waves,
                    "enrolled": enrolled[lab_id],
                    "package": packages.get(lab_id),
                }
                for lab_id, students, waves in labs
            ],
            "results": results,
            "rerun_source": source,
            "rerun_counts": await ExamController(self.session, self.settings).rerun_counts(exam_id)
            if exam.published_at is not None
            else None,
        }

    async def audit_page(self, before_id: int | None, limit: int = 50) -> list[t.AuditEntry]:
        rows = await AuditRepo(self.session).page(before_id, limit)
        await end_read(self.session)
        return rows
