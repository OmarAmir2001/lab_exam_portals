"""What monitoring needs to know about the exam operation (docs/MONITORING.md): each lab's
last contact and PCs, waves whose results are overdue, sign-in failures, backups.

Read in one short transaction every METRICS_REFRESH_SECONDS by distributor-web and published
on its metrics listener; nothing here names a student or holds an exam secret.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.admin import waves_now_counts
from distributor.enums import ExamStatus
from distributor.models.repositories import ExamRepo, LabRepo, LoginFailureRepo, end_read


@dataclass(frozen=True)
class LabHealth:
    lab_id: str
    enrolled: bool
    last_contact: datetime | None
    working_pcs: int | None
    pending_pcs: int | None


@dataclass(frozen=True)
class BackupStatus:
    newest_archive: datetime | None
    restore_test_at: datetime | None
    restore_test_ok: bool | None


@dataclass(frozen=True)
class OpsSnapshot:
    taken_at: datetime
    labs: list[LabHealth]
    # published exams whose window has ended: exam ID -> waves that never sent results
    overdue_waves: dict[str, int]
    # published exams whose window is open now: (waves planned, waves whose results arrived)
    waves_now: tuple[int, int]
    login_failures: int  # in the last LOGIN_FAILURE_WINDOW_MINUTES
    backups: BackupStatus | None = None  # None when DISTRIBUTOR_BACKUP_DIR isn't set


async def ops_snapshot(
    session: AsyncSession, now: datetime, failure_window: timedelta
) -> OpsSnapshot:
    labs = await LabRepo(session).list_all()
    active = await ExamRepo(session).list_with_subjects()
    facts = await ExamRepo(session).schedule_facts([e.id for e, _, _ in active])
    failures = await LoginFailureRepo(session).total_since(now - failure_window)
    await end_read(session)
    overdue = {}
    for exam, _subject, _recipe in active:
        waves, received, _first, _labs = facts.get(exam.id, (0, 0, None, []))
        if exam.status is ExamStatus.PUBLISHED and exam.valid_until < now and received < waves:
            overdue[exam.id] = waves - received
    return OpsSnapshot(
        taken_at=now,
        labs=[
            LabHealth(
                lab.id,
                enrollment is not None,
                lab.last_contact_at,
                lab.working_pcs,
                lab.pending_pcs,
            )
            for lab, enrollment in labs
            if lab.removed_at is None
        ],
        overdue_waves=overdue,
        waves_now=waves_now_counts(active, facts, now),
        login_failures=failures,
    )
