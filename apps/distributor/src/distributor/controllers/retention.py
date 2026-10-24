"""Permanent removal of an exam's results after a retention period the coordinator sets.

Safe by default:
- The period is empty ("keep forever") until the coordinator sets one. Without it nothing can be
  purged, by hand or automatically.
- A purge is for **archived** exams only (the coordinator has declared them finished), once the
  period has passed since the end of the exam window (`exams.valid_until`).
- By hand: password re-check, a ticked box and the exam ID typed out. Automatically: only if the
  coordinator switched "remove automatically" on; off by default.
- A purge deletes the exam with everything it owns: results files, rosters, waves, wave codes,
  packages and their question links. One audit line records what was removed and by whom, with
  counts only (no student data). Database backups still hold the data until they age out.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.db import Database
from distributor.enums import AuditAction
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, end_read

logger = logging.getLogger(__name__)

SETTING_KEY = "results_retention"
MIN_RETENTION_DAYS = 30
MAX_RETENTION_DAYS = 3650
AUTO_ACTOR = "system:retention"
_AUTO_PURGE_LOCK = 0x6D6F6D74  # pg advisory lock id: one automatic run at a time


class RetentionError(ValueError):
    """A refusal the coordinator can act on; the message is shown on the page."""


@dataclass(frozen=True)
class RetentionPolicy:
    days: int | None  # None: keep forever
    auto_purge: bool
    updated_at: datetime | None = None
    updated_by: str | None = None


@dataclass(frozen=True)
class DueExam:
    exam: t.Exam
    kept_until: datetime


@dataclass(frozen=True)
class PurgeReport:
    exam_id: str
    title: str
    students: int
    results_files: int


def kept_until(exam: t.Exam, policy: RetentionPolicy) -> datetime | None:
    """When an exam's results may be removed, or None if they are kept forever."""
    if policy.days is None:
        return None
    return exam.valid_until + timedelta(days=policy.days)


class RetentionController:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def policy(self) -> RetentionPolicy:
        policy = await self.read_policy()
        await end_read(self.session)
        return policy

    async def read_policy(self) -> RetentionPolicy:
        row = await self.session.get(t.SystemSetting, SETTING_KEY)
        if row is None:
            return RetentionPolicy(days=None, auto_purge=False)
        return RetentionPolicy(
            days=row.value.get("days"),
            auto_purge=bool(row.value.get("auto_purge", False)),
            updated_at=row.updated_at,
            updated_by=row.updated_by,
        )

    async def set_policy(self, actor: str, days: int | None, auto_purge: bool) -> None:
        if days is not None and not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS:
            raise RetentionError(
                f"the retention period is {MIN_RETENTION_DAYS} to {MAX_RETENTION_DAYS} days, "
                "or empty to keep results forever"
            )
        if auto_purge and days is None:
            raise RetentionError("automatic removal needs a retention period")
        async with self.session.begin():
            row = await self.session.get(t.SystemSetting, SETTING_KEY, with_for_update=True)
            before = dict(row.value) if row else {"days": None, "auto_purge": False}
            value = {"days": days, "auto_purge": auto_purge}
            if row is None:
                self.session.add(
                    t.SystemSetting(
                        key=SETTING_KEY, value=value, updated_at=_now(), updated_by=actor
                    )
                )
            else:
                row.value, row.updated_at, row.updated_by = value, _now(), actor
            await AuditRepo(self.session).record(
                actor, AuditAction.RETENTION_CHANGED, before=before, after=value
            )

    async def due(self, now: datetime) -> list[DueExam]:
        """Archived exams whose retention period has passed."""
        found = await self._due(now)
        await end_read(self.session)
        return found

    async def _due(self, now: datetime) -> list[DueExam]:
        policy = await self.read_policy()
        if policy.days is None:
            return []
        rows = await self.session.scalars(
            select(t.Exam)
            .where(
                t.Exam.archived_at.is_not(None),
                t.Exam.valid_until <= now - timedelta(days=policy.days),
            )
            .order_by(t.Exam.valid_until)
        )
        return [DueExam(e, e.valid_until + timedelta(days=policy.days)) for e in rows]

    async def purge(self, exam_id: str, actor: str, now: datetime, typed_id: str) -> PurgeReport:
        if typed_id.strip() != exam_id:
            raise RetentionError("type the exam ID exactly to confirm the permanent removal")
        async with self.session.begin():
            return await self._purge(exam_id, actor, now)

    async def _purge(self, exam_id: str, actor: str, now: datetime) -> PurgeReport:
        policy = await self.read_policy()
        if policy.days is None:
            raise RetentionError(
                "no retention period is set: results are kept forever (Admin console → Settings)"
            )
        exam = await self.session.scalar(
            select(t.Exam).where(t.Exam.id == exam_id).with_for_update()
        )
        if exam is None:
            raise RetentionError("no such exam")
        if exam.archived_at is None:
            raise RetentionError("archive the exam first: only archived exams can be removed")
        until = kept_until(exam, policy)
        if until is not None and now < until:
            raise RetentionError(f"its results are kept until {until:%Y-%m-%d} (retention period)")

        students = await self.session.scalar(
            select(func.count()).where(t.RosterEntry.exam_id == exam_id)
        )
        files = await self.session.scalar(
            select(func.count()).where(t.ResultsFile.exam_id == exam_id)
        )
        await self.session.execute(delete(t.ResultsFile).where(t.ResultsFile.exam_id == exam_id))
        # rosters, waves, wave codes, packages and question links go with it (ON DELETE CASCADE)
        await self.session.execute(delete(t.Exam).where(t.Exam.id == exam_id))
        report = PurgeReport(exam_id, exam.title, int(students or 0), int(files or 0))
        await AuditRepo(self.session).record(
            actor,
            AuditAction.RESULTS_PURGED,
            exam_id=exam_id,
            title=exam.title,
            students=report.students,
            results_files=report.results_files,
            retention_days=policy.days,
            exam_ended=exam.valid_until.isoformat(),
        )
        return report


def _now() -> datetime:
    return datetime.now(UTC)


async def run_auto_purge(db: Database, now: datetime) -> list[str]:
    """One automatic pass: purge every due exam, if the coordinator switched it on.

    Each exam in its own transaction (one failure doesn't stop the rest). A Postgres advisory
    lock keeps two processes from running a pass at the same time.
    """
    async with db.sessionmaker() as session, session.begin():
        locked = await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:id)"), {"id": _AUTO_PURGE_LOCK}
        )
        if not locked:
            return []
        controller = RetentionController(session)
        policy = await controller.read_policy()
        if not policy.auto_purge or policy.days is None:
            return []
        due = [d.exam.id for d in await controller._due(now)]
        purged = []
        for exam_id in due:
            try:
                async with session.begin_nested():
                    await controller._purge(exam_id, AUTO_ACTOR, now)
                purged.append(exam_id)
            except RetentionError as exc:  # changed meanwhile (restored, policy edited): skip
                logger.warning("retention.skipped %s: %s", exam_id, exc)
        if purged:
            logger.info("retention.purged %s", ", ".join(purged))
        return purged
