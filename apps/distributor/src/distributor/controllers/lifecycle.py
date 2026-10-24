"""Removing things safely: retire, restore and delete questions; delete, cancel and archive exams.

The rule: nothing that students' marks depend on is ever deleted.

- A question version that went into any package is needed to mark the students who saw it. Such
  a question can only be *retired* (hidden from the bank and from new exams). Only a question that
  never went into a package can be deleted. The database enforces this too (package_questions has
  a RESTRICT foreign key), so a race between two people can't get around it.
- An exam that was ever published may be on a lab master already: it can't be deleted. It can be
  *cancelled* (no more downloads) while no results have arrived, and *archived* (hidden, read-only)
  at any time. Results that arrive for a cancelled exam are still accepted: student work is never
  dropped. An exam never published can be deleted with everything it owns.

Every action is audited; the web layer adds the password re-check and an explicit confirmation.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import AuditAction, ExamStatus, PackageStatus
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, end_read


class LifecycleError(ValueError):
    """A refusal the person can act on; the message is shown on the page."""


@dataclass(frozen=True)
class ExamUse:
    exam_id: str
    title: str
    status: ExamStatus


@dataclass(frozen=True)
class ExamImpact:
    """What deleting or cancelling an exam would touch, and which actions are allowed."""

    status: ExamStatus
    published: bool
    archived: bool
    labs: int
    waves: int
    students: int
    packages: int
    results: int

    @property
    def can_delete(self) -> bool:
        return not self.published and self.results == 0

    @property
    def can_cancel(self) -> bool:
        return self.status is ExamStatus.PUBLISHED and self.results == 0 and not self.archived

    @property
    def can_archive(self) -> bool:
        return self.published and not self.archived


def _now() -> datetime:
    return datetime.now(UTC)


class QuestionLifecycle:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def usage(self, subject_id: uuid.UUID, ids: list[str]) -> dict[str, list[ExamUse]]:
        """question id -> the exams any of its versions went into (via their packages)."""
        if not ids:
            return {}
        stmt = (
            select(t.PackageQuestion.question_id, t.Exam.id, t.Exam.title, t.Exam.status)
            .join(t.Package, t.Package.id == t.PackageQuestion.package_id)
            .join(t.Exam, t.Exam.id == t.Package.exam_id)
            .join(t.Question, (t.Question.id == t.PackageQuestion.question_id))
            .where(t.PackageQuestion.question_id.in_(set(ids)), t.Question.subject_id == subject_id)
            .distinct()
            .order_by(t.Exam.id)
        )
        found: dict[str, list[ExamUse]] = {}
        for question_id, exam_id, title, status in (await self.session.execute(stmt)).all():
            uses = found.setdefault(question_id, [])
            if all(u.exam_id != exam_id for u in uses):
                uses.append(ExamUse(exam_id, title, status))
        return found

    async def usage_report(self, subject_id: uuid.UUID, ids: list[str]) -> dict[str, list[ExamUse]]:
        """usage() for a page view (ends the read)."""
        found = await self.usage(subject_id, ids)
        await end_read(self.session)
        return found

    async def retired(self, subject_id: uuid.UUID) -> list[t.Question]:
        stmt = (
            select(t.Question)
            .where(t.Question.subject_id == subject_id, t.Question.retired_at.is_not(None))
            .order_by(t.Question.retired_at.desc())
        )
        rows = list((await self.session.scalars(stmt)).all())
        await end_read(self.session)
        return rows

    async def retire(self, subject: t.Subject, question_id: str, actor: str) -> None:
        async with self.session.begin():
            row = await self.session.scalar(
                select(t.Question)
                .where(
                    t.Question.id == question_id,
                    t.Question.subject_id == subject.id,
                    t.Question.is_current,
                )
                .with_for_update()
            )
            if row is None:
                raise LifecycleError("that question is not in the bank (already retired?)")
            row.is_current = False
            row.retired_at = _now()
            await AuditRepo(self.session).record(
                actor,
                AuditAction.QUESTION_RETIRED,
                subject=subject.code,
                question_id=question_id,
                version=row.version,
            )

    async def restore(self, subject: t.Subject, question_id: str, actor: str) -> None:
        async with self.session.begin():
            row = await self.session.scalar(
                select(t.Question)
                .where(
                    t.Question.id == question_id,
                    t.Question.subject_id == subject.id,
                    t.Question.retired_at.is_not(None),
                )
                .with_for_update()
            )
            if row is None:
                raise LifecycleError("that question is not retired")
            row.is_current = True
            row.retired_at = None
            await AuditRepo(self.session).record(
                actor,
                AuditAction.QUESTION_RESTORED,
                subject=subject.code,
                question_id=question_id,
                version=row.version,
            )

    async def delete(self, subject: t.Subject, question_id: str, actor: str) -> int:
        """Delete every version of a question that never went into a package."""
        async with self.session.begin():
            versions = list(
                (
                    await self.session.scalars(
                        select(t.Question)
                        .where(t.Question.id == question_id, t.Question.subject_id == subject.id)
                        .with_for_update()
                    )
                ).all()
            )
            if not versions:
                raise LifecycleError("no such question in this subject")
            used = (await self.usage(subject.id, [question_id])).get(question_id, [])
            if used:
                names = ", ".join(f"{u.title} ({u.exam_id})" for u in used)
                raise LifecycleError(
                    f"this question was used in {names}; students' marks depend on it. "
                    "Retire it instead: it leaves the bank and new exams, and old exams still mark."
                )
            try:
                await self.session.execute(
                    delete(t.Question).where(
                        t.Question.id == question_id, t.Question.subject_id == subject.id
                    )
                )
            except IntegrityError as exc:  # a package took it between the check and the delete
                raise LifecycleError("this question was just used in an exam; retire it") from exc
            await AuditRepo(self.session).record(
                actor,
                AuditAction.QUESTION_DELETED,
                subject=subject.code,
                question_id=question_id,
                versions=len(versions),
            )
        return len(versions)


class ExamLifecycle:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def impact(self, exam_id: str) -> ExamImpact:
        exam = await self.session.get(t.Exam, exam_id)
        if exam is None:
            raise LifecycleError("no such exam")
        impact = await self.impact_of(exam)
        await end_read(self.session)
        return impact

    async def impact_of(self, exam: t.Exam) -> ExamImpact:
        async def count(stmt) -> int:  # type: ignore[no-untyped-def]
            return int(await self.session.scalar(stmt) or 0)

        return ExamImpact(
            status=exam.status,
            published=exam.published_at is not None,
            archived=exam.archived_at is not None,
            labs=await count(select(func.count()).where(t.ExamLab.exam_id == exam.id)),
            waves=await count(select(func.count()).where(t.ExamWave.exam_id == exam.id)),
            students=await count(select(func.count()).where(t.RosterEntry.exam_id == exam.id)),
            packages=await count(select(func.count()).where(t.Package.exam_id == exam.id)),
            results=await count(select(func.count()).where(t.ResultsFile.exam_id == exam.id)),
        )

    async def _locked(self, exam_id: str) -> t.Exam:
        exam = await self.session.scalar(
            select(t.Exam).where(t.Exam.id == exam_id).with_for_update()
        )
        if exam is None:
            raise LifecycleError("no such exam")
        return exam

    async def delete(self, exam_id: str, actor: str) -> ExamImpact:
        async with self.session.begin():
            exam = await self._locked(exam_id)
            impact = await self.impact_of(exam)
            if impact.published:
                raise LifecycleError(
                    "this exam was published, so lab masters may hold it: it can't be deleted. "
                    "Cancel it (if no results have arrived) or archive it."
                )
            if impact.results:
                raise LifecycleError("results exist for this exam: archive it instead")
            try:
                # labs, waves, rosters, wave codes and packages go with it (ON DELETE CASCADE);
                # results would block it (RESTRICT), as would any question link problem.
                await self.session.execute(delete(t.Exam).where(t.Exam.id == exam_id))
                await self.session.flush()
            except IntegrityError as exc:
                raise LifecycleError("results arrived for this exam: archive it instead") from exc
            await AuditRepo(self.session).record(
                actor,
                AuditAction.EXAM_DELETED,
                exam_id=exam_id,
                title=exam.title,
                labs=impact.labs,
                waves=impact.waves,
                students=impact.students,
                packages=impact.packages,
            )
        return impact

    async def cancel(self, exam_id: str, actor: str) -> None:
        async with self.session.begin():
            exam = await self._locked(exam_id)
            impact = await self.impact_of(exam)
            if not impact.can_cancel:
                raise LifecycleError(
                    "only a published exam with no results yet can be cancelled"
                    if impact.results == 0
                    else "results have arrived for this exam: archive it instead"
                )
            exam.status = ExamStatus.CANCELLED
            await self.session.execute(
                update(t.Package)
                .where(t.Package.exam_id == exam_id, t.Package.status == PackageStatus.PUBLISHED)
                .values(status=PackageStatus.SUPERSEDED)
            )
            await AuditRepo(self.session).record(
                actor, AuditAction.EXAM_CANCELLED, exam_id=exam_id, packages=impact.packages
            )

    async def archive(self, exam_id: str, actor: str) -> None:
        async with self.session.begin():
            exam = await self._locked(exam_id)
            if exam.archived_at is not None:
                return  # already archived: nothing to do (safe to retry)
            if exam.published_at is None:
                raise LifecycleError("this exam was never published: delete it instead")
            exam.archived_at = _now()
            await AuditRepo(self.session).record(actor, AuditAction.EXAM_ARCHIVED, exam_id=exam_id)

    async def unarchive(self, exam_id: str, actor: str) -> None:
        async with self.session.begin():
            exam = await self._locked(exam_id)
            if exam.archived_at is None:
                return
            exam.archived_at = None
            await AuditRepo(self.session).record(
                actor, AuditAction.EXAM_UNARCHIVED, exam_id=exam_id
            )
