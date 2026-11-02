"""Changing an exam's labs before it is published (owner's request): add a lab, remove one."""

import pytest
from distributor.controllers.exams import ExamController, ExamError
from distributor.controllers.labs import LabController
from distributor.enums import AuditAction, ExamStatus
from distributor.models import tables as t
from distributor.models.repositories import ExamRepo
from sqlalchemy import func, select

from tests.distributor.test_exams_packages import (
    DISTRIBUTOR,
    RULES,
    _bank_and_recipe,
    _exam,
    _labs,
)
from tests.distributor.test_web_admin import _admin


async def _setup(db, settings, *, build: bool = False) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)  # lab-a (3 students on its roster) and lab-b (2), both enrolled
    async with db.sessionmaker() as session:
        await LabController(session).save_lab("lab-c", "Lab C", 4, "test")  # not in the exam
    await _exam(db, settings)
    if build:
        async with db.sessionmaker() as session:
            await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "t")


async def _count(db, model, *where) -> int:
    async with db.sessionmaker() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def _labs_of(db) -> list[str]:
    async with db.sessionmaker() as session:
        return await ExamRepo(session).lab_ids("cs101-mid")


async def test_removing_a_lab_takes_its_roster_waves_and_package_with_it(db, settings) -> None:
    await _setup(db, settings, build=True)
    async with db.sessionmaker() as session:
        removed = await ExamController(session, settings).remove_lab("cs101-mid", "lab-b", "t")
    assert removed == 2  # students on lab-b's roster
    assert await _labs_of(db) == ["lab-a"]
    for model in (t.RosterEntry, t.ExamWave, t.Package):
        assert await _count(db, model, model.lab_id == "lab-b") == 0, model.__name__
    assert await _count(db, t.RosterEntry, t.RosterEntry.lab_id == "lab-a") == 3  # untouched
    async with db.sessionmaker() as session:
        exam = await ExamRepo(session).get("cs101-mid")
    assert exam.status is ExamStatus.DRAFT  # packages must be rebuilt
    assert await _count(db, t.AuditEntry, t.AuditEntry.action == AuditAction.EXAM_LAB_REMOVED) == 1


async def test_an_exam_keeps_at_least_one_lab(db, settings) -> None:
    await _setup(db, settings)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).remove_lab("cs101-mid", "lab-b", "t")
    async with db.sessionmaker() as session:
        with pytest.raises(ExamError, match="at least one lab"):
            await ExamController(session, settings).remove_lab("cs101-mid", "lab-a", "t")


async def test_adding_a_lab_is_safe_to_repeat_and_needs_a_real_lab(db, settings) -> None:
    await _setup(db, settings, build=True)
    for _ in range(2):  # a double click changes nothing the second time
        async with db.sessionmaker() as session:
            await ExamController(session, settings).add_lab("cs101-mid", "lab-c", "t")
    assert sorted(await _labs_of(db)) == ["lab-a", "lab-b", "lab-c"]
    async with db.sessionmaker() as session:
        assert (await ExamRepo(session).get("cs101-mid")).status is ExamStatus.DRAFT
    async with db.sessionmaker() as session:
        with pytest.raises(ExamError, match="no lab"):
            await ExamController(session, settings).add_lab("cs101-mid", "lab-zz", "t")
    assert await _count(db, t.AuditEntry, t.AuditEntry.action == AuditAction.EXAM_LAB_ADDED) == 1


async def test_labs_are_fixed_once_the_exam_is_published(db, settings) -> None:
    await _setup(db, settings, build=True)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("cs101-mid", "t")
    for change in (
        lambda c: c.add_lab("cs101-mid", "lab-c", "t"),
        lambda c: c.remove_lab("cs101-mid", "lab-b", "t"),
    ):
        async with db.sessionmaker() as session:
            with pytest.raises(ExamError, match="published"):
                await change(ExamController(session, settings))
    assert sorted(await _labs_of(db)) == ["lab-a", "lab-b"]


async def test_the_coordinator_adds_and_removes_labs_from_the_exam_page(db, settings) -> None:
    await _setup(db, settings)
    admin = await _admin(db, settings)
    page = await admin.client.get("/admin/exams/cs101-mid")
    assert "Add a lab" in page.text and "Remove lab-b" in page.text

    added = await admin.client.post(
        "/admin/exams/cs101-mid/labs", data={"csrf_token": admin.csrf, "lab_id": "lab-c"}
    )
    assert added.headers["location"] == "/admin/exams/cs101-mid?done=lab_added"

    no_tick = await admin.client.post(
        "/admin/exams/cs101-mid/labs/lab-b/remove", data={"csrf_token": admin.csrf}
    )
    assert no_tick.status_code == 400 and "tick the box" in no_tick.text  # lab-b has students
    assert "lab-b" in await _labs_of(db)
    removed = await admin.client.post(
        "/admin/exams/cs101-mid/labs/lab-b/remove",
        data={"csrf_token": admin.csrf, "confirm": "yes"},
    )
    assert removed.headers["location"] == "/admin/exams/cs101-mid?done=lab_removed"
    empty = await admin.client.post(  # lab-c has no students: no box needed
        "/admin/exams/cs101-mid/labs/lab-c/remove", data={"csrf_token": admin.csrf}
    )
    assert empty.headers["location"] == "/admin/exams/cs101-mid?done=lab_removed"
    assert await _labs_of(db) == ["lab-a"]


async def test_waves_are_planned_on_the_working_pcs_the_master_reported(db, settings) -> None:
    await _setup(db, settings)  # lab-a: 2 planned seats, 3 students -> waves 1-2
    async with db.sessionmaker() as session, session.begin():
        lab = await session.get(t.Lab, "lab-a")
        lab.working_pcs, lab.out_of_service_pcs, lab.pending_pcs = 1, 1, 0
    from tests.distributor.helpers import roster_xlsx

    rows = [("2026001", "A", None), ("2026002", "B", None), ("2026003", "C", None)]
    async with db.sessionmaker() as session:
        await ExamController(session, settings).import_roster(
            "cs101-mid", "lab-a", roster_xlsx(rows), "t"
        )
    async with db.sessionmaker() as session:
        waves = sorted({r.wave for r in await ExamRepo(session).roster("cs101-mid", "lab-a")})
    assert waves == [1, 2, 3]  # one working PC: one student per wave


async def test_the_labs_page_shows_and_edits_lab_details(db, settings) -> None:
    await _setup(db, settings)
    admin = await _admin(db, settings)
    saved = await admin.client.post(
        "/admin/labs",
        data={
            "csrf_token": admin.csrf,
            "lab_id": "lab-c",
            "name": "Lab C",
            "location": "Building B, 2nd floor",
            "seats": "30",
        },
    )
    assert saved.status_code == 303
    page = await admin.client.get("/admin/labs")
    assert "Building B, 2nd floor" in page.text and "Not reported yet" in page.text
    assert "lab.yaml" not in page.text  # nothing about files people can't see
