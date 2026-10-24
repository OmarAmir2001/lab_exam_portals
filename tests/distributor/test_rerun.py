"""Running an exam again as a new exam: same roster, only those who missed it, or a new one."""

from datetime import timedelta

import pytest
from distributor.controllers.exams import ExamController, ExamError, RosterChoice
from distributor.enums import ExamStatus
from distributor.models import tables as t
from distributor.models.repositories import ExamRepo, PackageRepo
from exam_core.enums import QuestionType
from exam_core.recipe import RecipeRule
from sqlalchemy import select

from tests.distributor.test_exams_packages import (
    DISTRIBUTOR,
    FROM,
    RULES,
    _bank_and_recipe,
    _exam,
    _labs,
)
from tests.distributor.test_web_admin import _admin

LATER = FROM + timedelta(days=14)
SMALL = (
    RecipeRule(type=QuestionType.MCQ, count=1),
    RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
)


async def _published(db, settings, rules=RULES) -> None:
    """cs101-mid: lab-a (2026001-2026003, 2 seats: waves 1-2) and lab-b (2026101-2026102)."""
    await _bank_and_recipe(db, settings, rules)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "t")
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("cs101-mid", "t")


async def _results(db, students: list[tuple[str, str]]) -> None:
    """lab-a wave 1's results: (student_id, status)."""
    async with db.sessionmaker() as session, session.begin():
        package = await session.scalar(
            select(t.Package).where(t.Package.exam_id == "cs101-mid", t.Package.lab_id == "lab-a")
        )
        statuses = [s for _, s in students]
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
                    "students": [{"student_id": sid, "status": st} for sid, st in students],
                    "counts": {
                        "roster": len(students),
                        "checked_in": sum(s != "absent" for s in statuses),
                        "submitted": statuses.count("submitted"),
                        "locked_by_timeout": statuses.count("locked_by_timeout"),
                    },
                },
                receipt=b"r",
            )
        )


async def _rerun(db, settings, roster: RosterChoice, *, exam_id="cs101-makeup", avoid=False):
    async with db.sessionmaker() as session:
        return await ExamController(session, settings).create_rerun(
            "cs101-mid",
            exam_id=exam_id,
            title="CS101 Midterm (make-up)",
            valid_from=LATER,
            valid_until=LATER + timedelta(days=1),
            roster=roster,
            avoid_previous=avoid,
            actor="coordinator",
        )


async def _roster(db, exam_id: str) -> dict[str, tuple[str, int]]:
    async with db.sessionmaker() as session:
        rows = (
            await session.scalars(select(t.RosterEntry).where(t.RosterEntry.exam_id == exam_id))
        ).all()
    return {r.student_id: (r.lab_id, r.wave) for r in rows}


async def _codes(db, exam_id: str) -> set[str]:
    async with db.sessionmaker() as session:
        rows = (
            await session.scalars(select(t.ExamWave).where(t.ExamWave.exam_id == exam_id))
        ).all()
    return {w.wave_code for w in rows}


async def test_same_roster_copies_everyone_with_new_wave_codes(db, settings) -> None:
    await _published(db, settings)
    assert await _rerun(db, settings, RosterChoice.SAME) == 5
    assert await _roster(db, "cs101-makeup") == await _roster(db, "cs101-mid")
    assert not (await _codes(db, "cs101-makeup")) & (await _codes(db, "cs101-mid"))
    async with db.sessionmaker() as session:
        exam = await ExamRepo(session).get("cs101-makeup")
        source = await ExamRepo(session).get("cs101-mid")
    assert (exam.rerun_of, exam.status, exam.published_at) == ("cs101-mid", ExamStatus.DRAFT, None)
    assert (exam.subject_id, exam.recipe_id, exam.duration_seconds) == (
        source.subject_id,
        source.recipe_id,
        source.duration_seconds,
    )


async def test_only_those_who_missed_it(db, settings) -> None:
    await _published(db, settings)
    await _results(db, [("2026001", "submitted"), ("2026002", "absent")])
    assert await _rerun(db, settings, RosterChoice.MISSED) == 1
    assert await _roster(db, "cs101-makeup") == {"2026002": ("lab-a", 1)}
    async with db.sessionmaker() as session:
        assert await ExamRepo(session).lab_ids("cs101-makeup") == ["lab-a"]  # only labs needed


async def test_missed_needs_results_and_someone_who_missed(db, settings) -> None:
    await _published(db, settings)
    with pytest.raises(ExamError, match="no results"):
        await _rerun(db, settings, RosterChoice.MISSED)
    await _results(db, [("2026001", "submitted"), ("2026002", "locked_by_timeout")])
    with pytest.raises(ExamError, match="nobody"):
        await _rerun(db, settings, RosterChoice.MISSED)


async def test_new_roster_keeps_the_labs_and_starts_empty(db, settings) -> None:
    await _published(db, settings)
    assert await _rerun(db, settings, RosterChoice.NEW) == 0
    assert await _roster(db, "cs101-makeup") == {}
    async with db.sessionmaker() as session:
        assert sorted(await ExamRepo(session).lab_ids("cs101-makeup")) == ["lab-a", "lab-b"]


async def test_only_a_published_exam_can_run_again_and_ids_stay_unique(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    with pytest.raises(ExamError, match="published"):
        await _rerun(db, settings, RosterChoice.SAME)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "t")
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("cs101-mid", "t")
    with pytest.raises(ExamError, match="already exists"):
        await _rerun(db, settings, RosterChoice.SAME, exam_id="cs101-mid")


async def test_avoiding_repeats_leaves_out_every_question_the_original_used(db, settings) -> None:
    # a small recipe: the bank can fill it twice over whatever the original's random pools took
    await _published(db, settings, SMALL)
    await _rerun(db, settings, RosterChoice.SAME, avoid=True)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-makeup", DISTRIBUTOR, "t")

    async def used(exam_id: str) -> set[str]:
        async with db.sessionmaker() as session:
            return {
                ref[0]
                for p in await PackageRepo(session).current_for_exam(exam_id)
                for ref in p.question_refs
            }

    first, second = await used("cs101-mid"), await used("cs101-makeup")
    assert first and second and not first & second


async def test_avoiding_repeats_can_be_switched_off_before_publishing(db, settings) -> None:
    await _published(db, settings)
    await _rerun(db, settings, RosterChoice.SAME, avoid=True)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).set_avoid_previous("cs101-makeup", False, "t")
    async with db.sessionmaker() as session:
        assert (await ExamRepo(session).get("cs101-makeup")).avoid_previous_questions is False
    async with db.sessionmaker() as session:
        with pytest.raises(ExamError, match="re-run"):
            await ExamController(session, settings).set_avoid_previous("cs101-mid", True, "t")


async def test_the_coordinator_runs_an_exam_again_from_its_page(db, settings) -> None:
    await _published(db, settings)
    admin = await _admin(db, settings)
    page = await admin.client.get("/admin/exams/cs101-mid")
    assert "Run again" in page.text and "Same roster (5 students)" in page.text
    created = await admin.client.post(
        "/admin/exams/cs101-mid/rerun",
        data={
            "csrf_token": admin.csrf,
            "exam_id": "cs101-makeup",
            "title": "CS101 Midterm (make-up)",
            "valid_from": "2026-11-15T08:00",
            "valid_until": "2026-11-15T16:00",
            "roster": "same",
            "avoid_previous": "yes",
        },
    )
    assert created.headers["location"] == "/admin/exams/cs101-makeup?done=rerun_created"
    page = await admin.client.get("/admin/exams/cs101-makeup")
    assert "Re-run of" in page.text and 'href="/admin/exams/cs101-mid"' in page.text
    assert "Avoid questions used in" in page.text
