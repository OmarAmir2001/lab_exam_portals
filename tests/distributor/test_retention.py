"""Permanent removal of an exam's results after a retention period the coordinator sets.

Nothing is removed by default: the period is empty ("keep forever") until set, a purge is a
manual, confirmed action, and automatic purging is a separate setting that is off by default.
Only archived exams whose period has passed can be purged.
"""

from datetime import UTC, datetime, timedelta

import pytest
from distributor.controllers.retention import (
    MIN_RETENTION_DAYS,
    RetentionController,
    RetentionError,
    run_auto_purge,
)
from distributor.enums import AuditAction
from distributor.models import tables as t
from sqlalchemy import func, select, update

from tests.distributor.test_exams_packages import FROM
from tests.distributor.test_lifecycle import _built, _count, _fake_results, _publish
from tests.distributor.test_web_admin import _admin

EXAM_END = FROM + timedelta(days=2)  # valid_until of the test exam
LONG_AFTER = EXAM_END + timedelta(days=400)


async def _finished(db, settings, *, archive: bool = True) -> None:
    """A published exam with results, archived (or not)."""
    await _built(db, settings)
    await _publish(db, settings)
    await _fake_results(db)
    if archive:
        async with db.sessionmaker() as session, session.begin():
            await session.execute(update(t.Exam).values(archived_at=EXAM_END))


async def _policy(db, days: int | None, auto: bool = False) -> None:
    async with db.sessionmaker() as session:
        await RetentionController(session).set_policy("coordinator", days, auto)


async def test_by_default_nothing_is_ever_removed(db, settings) -> None:
    await _finished(db, settings)
    async with db.sessionmaker() as session:
        policy = await RetentionController(session).policy()
    assert (policy.days, policy.auto_purge) == (None, False)
    async with db.sessionmaker() as session:
        assert await RetentionController(session).due(LONG_AFTER) == []
    async with db.sessionmaker() as session:
        with pytest.raises(RetentionError, match="no retention period"):
            await RetentionController(session).purge(
                "cs101-mid", "coordinator", LONG_AFTER, "cs101-mid"
            )
    assert await run_auto_purge(db, LONG_AFTER) == []
    assert await _count(db, t.ResultsFile) == 1


async def test_the_policy_is_validated_and_audited(db, settings) -> None:
    async with db.sessionmaker() as session:
        controller = RetentionController(session)
        with pytest.raises(RetentionError):
            await controller.set_policy("coordinator", MIN_RETENTION_DAYS - 1, False)
    async with db.sessionmaker() as session:
        with pytest.raises(RetentionError, match="automatic"):
            await RetentionController(session).set_policy("coordinator", None, True)
    await _policy(db, 365)
    async with db.sessionmaker() as session:
        policy = await RetentionController(session).policy()
    assert (policy.days, policy.auto_purge, policy.updated_by) == (365, False, "coordinator")
    assert await _count(db, t.AuditEntry, t.AuditEntry.action == AuditAction.RETENTION_CHANGED) == 1


async def test_only_archived_exams_past_their_period_can_be_purged(db, settings) -> None:
    await _finished(db, settings, archive=False)
    await _policy(db, 365)
    async with db.sessionmaker() as session:
        with pytest.raises(RetentionError, match="archive"):
            await RetentionController(session).purge(
                "cs101-mid", "coordinator", LONG_AFTER, "cs101-mid"
            )
    async with db.sessionmaker() as session, session.begin():
        await session.execute(update(t.Exam).values(archived_at=EXAM_END))

    too_early = EXAM_END + timedelta(days=364)
    async with db.sessionmaker() as session:
        assert await RetentionController(session).due(too_early) == []
        with pytest.raises(RetentionError, match="kept until"):
            await RetentionController(session).purge(
                "cs101-mid", "coordinator", too_early, "cs101-mid"
            )
    async with db.sessionmaker() as session:
        due = await RetentionController(session).due(EXAM_END + timedelta(days=366))
    assert [d.exam.id for d in due] == ["cs101-mid"]


async def test_a_purge_removes_the_exam_and_its_student_data_and_leaves_one_audit_line(
    db, settings
) -> None:
    await _finished(db, settings)
    await _policy(db, 365)
    async with db.sessionmaker() as session:
        with pytest.raises(RetentionError, match="type the exam ID"):
            await RetentionController(session).purge(
                "cs101-mid", "coordinator", LONG_AFTER, "cs101"
            )
    async with db.sessionmaker() as session:
        report = await RetentionController(session).purge(
            "cs101-mid", "coordinator", LONG_AFTER, "cs101-mid"
        )
    assert (report.students, report.results_files) == (5, 1)
    for model in (t.Exam, t.RosterEntry, t.ExamWave, t.Package, t.PackageQuestion, t.ResultsFile):
        assert await _count(db, model) == 0, model.__name__
    async with db.sessionmaker() as session:
        entry = await session.scalar(
            select(t.AuditEntry).where(t.AuditEntry.action == AuditAction.RESULTS_PURGED)
        )
    assert entry.details["exam_id"] == "cs101-mid" and entry.details["students"] == 5
    assert "2026001" not in str(entry.details)  # the audit line holds no student data


async def test_automatic_purging_runs_only_when_switched_on(db, settings) -> None:
    await _finished(db, settings)
    await _policy(db, 365, auto=False)
    assert await run_auto_purge(db, LONG_AFTER) == []
    assert await _count(db, t.Exam) == 1

    await _policy(db, 365, auto=True)
    assert await run_auto_purge(db, EXAM_END + timedelta(days=10)) == []  # not due yet
    assert await run_auto_purge(db, LONG_AFTER) == ["cs101-mid"]
    assert await _count(db, t.Exam) == 0
    async with db.sessionmaker() as session:
        actor = await session.scalar(
            select(t.AuditEntry.actor).where(t.AuditEntry.action == AuditAction.RESULTS_PURGED)
        )
    assert actor == "system:retention"


async def test_unarchived_exams_are_never_purged_automatically(db, settings) -> None:
    await _finished(db, settings, archive=False)
    await _policy(db, 365, auto=True)
    assert await run_auto_purge(db, LONG_AFTER) == []
    assert await _count(db, t.ResultsFile) == 1


# ---- the web ---------------------------------------------------------------------------------


async def test_the_coordinator_sets_the_period_and_purges_from_the_pages(db, settings) -> None:
    await _finished(db, settings)
    admin = await _admin(db, settings)
    page = await admin.client.get("/admin/settings")
    assert page.status_code == 200 and "Keep forever" in page.text

    saved = await admin.client.post(
        "/admin/settings", data={"csrf_token": admin.csrf, "retention_days": "30"}
    )
    assert saved.headers["location"] == "/admin/settings?done=retention_saved"

    async with db.sessionmaker() as session, session.begin():  # the exam ended long ago
        await session.execute(
            update(t.Exam).values(
                valid_from=datetime.now(UTC) - timedelta(days=62),
                valid_until=datetime.now(UTC) - timedelta(days=60),
            )
        )
    settings_page = await admin.client.get("/admin/settings")
    assert "cs101-mid" in settings_page.text  # listed as due
    exam_page = await admin.client.get("/admin/exams/cs101-mid")
    assert "Permanently remove" in exam_page.text

    wrong = await admin.client.post(
        "/admin/exams/cs101-mid/purge",
        data={"csrf_token": admin.csrf, "confirm": "yes", "typed_id": "nope"},
    )
    assert wrong.status_code == 400 and "type the exam ID" in wrong.text
    done = await admin.client.post(
        "/admin/exams/cs101-mid/purge",
        data={"csrf_token": admin.csrf, "confirm": "yes", "typed_id": "cs101-mid"},
    )
    assert done.headers["location"] == "/admin/exams?done=exam_purged"
    async with db.sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(t.ResultsFile)) == 0


async def test_settings_and_purges_need_the_password_check(db, settings) -> None:
    await _finished(db, settings)
    admin = await _admin(db, settings, confirmed=False)
    for path, form in (
        ("/admin/settings", {"retention_days": "30"}),
        ("/admin/exams/cs101-mid/purge", {"confirm": "yes", "typed_id": "cs101-mid"}),
    ):
        response = await admin.client.post(path, data={"csrf_token": admin.csrf, **form})
        assert response.headers["location"].startswith("/confirm-password"), path
