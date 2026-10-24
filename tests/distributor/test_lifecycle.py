"""Removing things safely: question versions that marks depend on can't be deleted (only
retired); an exam can be deleted only if it was never published, cancelled only without results,
and archived once published. The database enforces the core rules too."""

import pytest
from distributor.controllers.exams import ExamController, ExamError
from distributor.controllers.lifecycle import ExamLifecycle, LifecycleError, QuestionLifecycle
from distributor.enums import AuditAction, ExamStatus
from distributor.models import tables as t
from distributor.models.repositories import ExamRepo, PackageRepo, QuestionRepo, SubjectRepo
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from tests.distributor.helpers import PASSWORD, add_doctor, roster_xlsx, signed_in
from tests.distributor.test_exams_packages import (
    DISTRIBUTOR,
    FROM,
    RULES,
    _bank_and_recipe,
    _exam,
    _labs,
)
from tests.distributor.test_web_admin import _admin


async def _built(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "test")


async def _publish(db, settings) -> None:
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("cs101-mid", "test")


async def _subject(db) -> t.Subject:
    async with db.sessionmaker() as session:
        return await SubjectRepo(session).by_code("CS101")


async def _used_and_unused(db) -> tuple[str, str]:
    """A question that went into a package, and one that didn't (word bank: not in RULES)."""
    async with db.sessionmaker() as session:
        used = await session.scalar(select(t.PackageQuestion.question_id).limit(1))
        unused = await session.scalar(
            select(t.Question.id).where(t.Question.type == "word_bank", t.Question.is_current)
        )
    return used, unused


async def _count(db, model, *where) -> int:
    async with db.sessionmaker() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def _fake_results(db) -> None:
    """A stored results file for lab-a wave 1 (only its existence matters here)."""
    async with db.sessionmaker() as session, session.begin():
        package = await session.scalar(
            select(t.Package).where(t.Package.exam_id == "cs101-mid", t.Package.lab_id == "lab-a")
        )
        session.add(
            t.ResultsFile(
                results_id="r" * 32,
                lab_id="lab-a",
                exam_id="cs101-mid",
                package_id=package.id,
                wave=1,
                data=b"x",
                sha256="0" * 64,
                payload={
                    "counts": {
                        "roster": 2,
                        "checked_in": 0,
                        "submitted": 0,
                        "locked_by_timeout": 0,
                    },
                    "students": [],
                },
                receipt=b"r",
            )
        )


# ---- the database --------------------------------------------------------------------------


async def test_the_database_refuses_to_delete_a_question_version_in_a_package(db, settings) -> None:
    await _built(db, settings)
    async with db.sessionmaker() as session:
        refs = sum(
            len(p.question_refs) for p in await PackageRepo(session).current_for_exam("cs101-mid")
        )
    assert await _count(db, t.PackageQuestion) == refs > 0
    used, _ = await _used_and_unused(db)
    async with db.sessionmaker() as session:
        with pytest.raises(IntegrityError):
            async with session.begin():
                await session.execute(delete(t.Question).where(t.Question.id == used))


async def test_the_database_refuses_to_delete_an_exam_with_results(db, settings) -> None:
    await _built(db, settings)
    await _publish(db, settings)
    await _fake_results(db)
    async with db.sessionmaker() as session:
        with pytest.raises(IntegrityError):
            async with session.begin():
                await session.execute(delete(t.Exam).where(t.Exam.id == "cs101-mid"))


# ---- questions -----------------------------------------------------------------------------


async def test_unused_questions_can_be_deleted_used_ones_only_retired(db, settings) -> None:
    await _built(db, settings)
    subject = await _subject(db)
    used, unused = await _used_and_unused(db)

    async with db.sessionmaker() as session:
        assert await QuestionLifecycle(session).delete(subject, unused, "dr.amal") == 1
    assert await _count(db, t.Question, t.Question.id == unused) == 0

    async with db.sessionmaker() as session:
        with pytest.raises(LifecycleError, match="CS101 Midterm"):
            await QuestionLifecycle(session).delete(subject, used, "dr.amal")

    async with db.sessionmaker() as session:
        await QuestionLifecycle(session).retire(subject, used, "dr.amal")
    async with db.sessionmaker() as session:
        bank = {q.id for q in await QuestionRepo(session).current_bank(subject.id)}
    assert used not in bank  # gone from the bank, recipe checks and new packages
    assert await _count(db, t.Question, t.Question.id == used) >= 1  # still stored for marking

    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "test")
    async with db.sessionmaker() as session:
        new_refs = {
            ref[0]
            for p in await PackageRepo(session).current_for_exam("cs101-mid")
            for ref in p.question_refs
        }
    assert used not in new_refs

    async with db.sessionmaker() as session:
        await QuestionLifecycle(session).restore(subject, used, "dr.amal")
    async with db.sessionmaker() as session:
        assert used in {q.id for q in await QuestionRepo(session).current_bank(subject.id)}


# ---- exams ---------------------------------------------------------------------------------


async def test_an_unpublished_exam_is_deleted_with_everything_it_owns(db, settings) -> None:
    await _built(db, settings)
    async with db.sessionmaker() as session:
        impact = await ExamLifecycle(session).impact("cs101-mid")
    assert impact.can_delete and not impact.can_cancel and not impact.can_archive
    assert (impact.labs, impact.students, impact.packages) == (2, 5, 2)

    async with db.sessionmaker() as session:
        await ExamLifecycle(session).delete("cs101-mid", "coordinator")
    for model in (t.Exam, t.ExamLab, t.ExamWave, t.RosterEntry, t.Package, t.PackageQuestion):
        assert await _count(db, model) == 0, model.__name__
    assert await _count(db, t.AuditEntry, t.AuditEntry.action == AuditAction.EXAM_DELETED) == 1

    used, _ = await _used_and_unused(db)
    assert used is None  # no package links left: every question is free to delete again


async def test_a_published_exam_is_cancelled_then_archived_never_deleted(db, settings) -> None:
    await _built(db, settings)
    await _publish(db, settings)
    async with db.sessionmaker() as session:
        with pytest.raises(LifecycleError, match="published"):
            await ExamLifecycle(session).delete("cs101-mid", "coordinator")

    async with db.sessionmaker() as session:
        await ExamLifecycle(session).cancel("cs101-mid", "coordinator")
    async with db.sessionmaker() as session:
        exam = await ExamRepo(session).get("cs101-mid")
        listed = await PackageRepo(session).published_for_lab("lab-a", FROM)
    assert exam.status is ExamStatus.CANCELLED and exam.published_at is not None
    assert listed == []  # lab masters can no longer download it

    attempts = (
        lambda c: c.publish("cs101-mid", "t"),
        lambda c: c.build_packages("cs101-mid", DISTRIBUTOR, "t"),
        lambda c: c.import_roster("cs101-mid", "lab-a", roster_xlsx([("1", "A", 1)]), "t"),
    )
    for attempt in attempts:  # each in its own session, as each web request is
        async with db.sessionmaker() as session:
            with pytest.raises(ExamError, match="cancelled"):
                await attempt(ExamController(session, settings))

    async with db.sessionmaker() as session:
        await ExamLifecycle(session).archive("cs101-mid", "coordinator")
        await ExamLifecycle(session).archive("cs101-mid", "coordinator")  # safe to repeat
    async with db.sessionmaker() as session:
        assert await ExamRepo(session).list_with_subjects() == []
        assert len(await ExamRepo(session).list_with_subjects(archived=True)) == 1
    async with db.sessionmaker() as session:
        await ExamLifecycle(session).unarchive("cs101-mid", "coordinator")
    async with db.sessionmaker() as session:
        assert len(await ExamRepo(session).list_with_subjects()) == 1


async def test_results_freeze_the_exam(db, settings) -> None:
    await _built(db, settings)
    await _publish(db, settings)
    await _fake_results(db)
    async with db.sessionmaker() as session:
        with pytest.raises(LifecycleError, match="results"):
            await ExamLifecycle(session).cancel("cs101-mid", "coordinator")
    async with db.sessionmaker() as session:
        controller = ExamController(session, settings)
        with pytest.raises(ExamError, match="results have arrived"):
            await controller.build_packages("cs101-mid", DISTRIBUTOR, "t")
    async with db.sessionmaker() as session:
        impact = await ExamLifecycle(session).impact("cs101-mid")
    assert impact.can_archive and not impact.can_delete and not impact.can_cancel


# ---- the web: owners only, password re-check, explicit confirmation ------------------------


async def test_doctors_retire_and_delete_their_questions_after_a_password_check(
    db, settings
) -> None:
    await _built(db, settings)
    used, unused = await _used_and_unused(db)
    await add_doctor(db, settings, "dr.other")
    other = await signed_in(db, settings, "dr.other")
    refused = await other.client.post(
        f"/subjects/CS101/questions/{used}/retire", data={"csrf_token": other.csrf}
    )
    assert refused.status_code == 404  # not their subject: not found, never a password prompt

    owner = await signed_in(db, settings, "dr.amal")
    asked = await owner.client.post(
        f"/subjects/CS101/questions/{used}/retire", data={"csrf_token": owner.csrf}
    )
    assert asked.headers["location"].startswith("/confirm-password?next=/subjects/CS101/questions")
    confirmed = await owner.client.post(
        "/confirm-password",
        data={"csrf_token": owner.csrf, "password": PASSWORD, "next": "/subjects/CS101/questions"},
    )
    assert confirmed.headers["location"] == "/subjects/CS101/questions?done=password_confirmed"

    bank = await owner.client.get("/subjects/CS101/questions")
    assert "Used in 1 exam" in bank.text and "Not used in any exam" in bank.text

    retired = await owner.client.post(
        f"/subjects/CS101/questions/{used}/retire", data={"csrf_token": owner.csrf}
    )
    assert retired.headers["location"] == "/subjects/CS101/questions?done=retired"
    listing = await owner.client.get("/subjects/CS101/questions/retired")
    assert used in listing.text and "Restore to the bank" in listing.text

    no_tick = await owner.client.post(
        f"/subjects/CS101/questions/{unused}/delete", data={"csrf_token": owner.csrf}
    )
    assert no_tick.status_code == 400 and "Tick the box" in no_tick.text
    blocked = await owner.client.post(
        f"/subjects/CS101/questions/{used}/delete",
        data={"csrf_token": owner.csrf, "confirm": "yes", "back_to": "retired"},
    )
    assert blocked.status_code == 400 and "students&#39; marks depend on it" in blocked.text
    deleted = await owner.client.post(
        f"/subjects/CS101/questions/{unused}/delete",
        data={"csrf_token": owner.csrf, "confirm": "yes"},
    )
    assert deleted.headers["location"] == "/subjects/CS101/questions?done=deleted"


async def test_the_coordinator_deletes_an_unpublished_exam_from_its_page(db, settings) -> None:
    await _built(db, settings)
    admin = await _admin(db, settings)
    page = await admin.client.get("/admin/exams/cs101-mid")
    assert "Delete exam" in page.text and "5 students on its rosters" in page.text
    assert "Archive exam" not in page.text  # never published: delete, don't archive

    no_tick = await admin.client.post(
        "/admin/exams/cs101-mid/delete", data={"csrf_token": admin.csrf}
    )
    assert no_tick.status_code == 400 and "tick the box" in no_tick.text
    done = await admin.client.post(
        "/admin/exams/cs101-mid/delete", data={"csrf_token": admin.csrf, "confirm": "yes"}
    )
    assert done.headers["location"] == "/admin/exams?done=exam_deleted"
    assert await _count(db, t.Exam) == 0


async def test_archived_exams_leave_the_lists_but_not_the_results(db, settings) -> None:
    await _built(db, settings)
    await _publish(db, settings)
    admin = await _admin(db, settings)
    archived = await admin.client.post(
        "/admin/exams/cs101-mid/archive", data={"csrf_token": admin.csrf}
    )
    assert archived.headers["location"] == "/admin/exams/cs101-mid?done=exam_archived"
    link = 'href="/admin/exams/cs101-mid"'
    assert link not in (await admin.client.get("/admin/exams")).text
    assert link in (await admin.client.get("/admin/exams?archived=true")).text
    assert 'href="/results/cs101-mid"' not in (await admin.client.get("/results")).text
    assert 'href="/results/cs101-mid"' in (await admin.client.get("/results?archived=true")).text
    assert (await admin.client.get("/results/cs101-mid")).status_code == 200
