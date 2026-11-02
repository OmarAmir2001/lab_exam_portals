"""The exam engine end to end on a real database: check, create and build, retry, schedule."""

import io
from datetime import date, time, timedelta

import pytest
from distributor.controllers.engine import EngineError, ExamEngine, PlanError
from distributor.controllers.labs import LabController
from distributor.controllers.roster_source import RosterSourceError, SimulatedRosterSource
from distributor.enums import ExamStatus
from distributor.models import tables as t
from distributor.models.repositories import ExamRepo, PackageRepo
from exam_core.package import open_meta, verify_package
from exam_core.wavecode import KdfParams
from openpyxl import load_workbook
from sqlalchemy import select

from tests.distributor.test_engine_plan import GOOD, _plan
from tests.distributor.test_exams_packages import DISTRIBUTOR, LABS, RULES, _bank_and_recipe, _labs

SOURCE = SimulatedRosterSource(students_per_course=7)  # 2 labs x 2 PCs: 2 waves


class BrokenSource:
    kind = SimulatedRosterSource.kind

    async def students(self, course_code: str, term: str | None = None):
        raise RosterSourceError("the roster API did not answer in time")


async def _upload(db, settings, rows: list[dict], source=SOURCE):
    async with db.sessionmaker() as session:
        engine = ExamEngine(session, settings, source)
        plan_id = await engine.upload("plan.xlsx", _plan(rows), "coordinator")
    return plan_id


def _engine(session, settings, source=SOURCE) -> ExamEngine:
    return ExamEngine(session, settings, source)


@pytest.fixture
async def ready(db, settings):
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)  # lab-a, lab-b: enrolled, 2 seats each


ROW = {**GOOD, "exam_id": "cs101-final", "date": date(2026, 12, 20), "first_wave_start": time(9)}


async def test_check_shows_the_split_and_times_and_writes_nothing(db, settings, ready) -> None:
    plan_id = await _upload(db, settings, [ROW])
    async with db.sessionmaker() as session:
        report = await _engine(session, settings).check(plan_id)
    (row,) = report["rows"]
    assert (report["ready"], report["problems"], row["status"]) == (1, 0, "ready")
    assert row["students"] == 7
    assert {(lab["lab_id"], lab["students"], lab["waves"]) for lab in row["labs"]} == {
        ("lab-a", 4, 2),
        ("lab-b", 3, 2),
    }
    assert [s[11:16] for s in row["starts"]] == ["07:00", "08:15"]  # 09:00 Cairo is 07:00 UTC
    async with db.sessionmaker() as session:
        assert await ExamRepo(session).get("cs101-final") is None


async def test_problems_are_reported_per_row(db, settings, ready) -> None:
    async with db.sessionmaker() as session:
        await LabController(session).save_lab("lab-c", "Not enrolled", 30, "t")
    rows = [
        {**ROW, "exam_id": "e1", "subject": "NOPE"},
        {**ROW, "exam_id": "e2", "recipe": "Nope"},
        {**ROW, "exam_id": "e3", "labs": "lab-c"},
        {**ROW, "exam_id": "e4", "labs": "lab-zz"},
        {**ROW, "exam_id": "e5"},
        {**ROW, "exam_id": "e6"},  # same labs, same time as e5
    ]
    plan_id = await _upload(db, settings, rows)
    async with db.sessionmaker() as session:
        report = await _engine(session, settings).check(plan_id)
    problems = {r["exam_id"]: " ".join(r["problems"]) for r in report["rows"]}
    assert "no subject NOPE" in problems["e1"]
    assert "no approved recipe" in problems["e2"]
    assert "not enrolled" in problems["e3"]
    assert "no lab lab-zz" in problems["e4"]
    assert problems["e5"] == ""
    assert "booked for e5" in problems["e6"]

    async with db.sessionmaker() as session:
        report = await _engine(session, settings, BrokenSource()).check(plan_id)
    assert "did not answer in time" in " ".join(report["rows"][4]["problems"])
    async with db.sessionmaker() as session:
        report = await _engine(session, settings, None).check(plan_id)
    assert "no roster source" in " ".join(report["rows"][4]["problems"])

    async with db.sessionmaker() as session:  # nothing is created while any row has a problem
        with pytest.raises(EngineError, match="problems"):
            await _engine(session, settings).apply(plan_id, DISTRIBUTOR, "coordinator")
    async with db.sessionmaker() as session:
        assert await ExamRepo(session).get("e5") is None


async def test_apply_creates_and_builds_and_can_be_repeated(db, settings, ready) -> None:
    rows = [ROW, {**ROW, "exam_id": "cs101-makeup", "date": date(2026, 12, 21)}]
    plan_id = await _upload(db, settings, rows)
    async with db.sessionmaker() as session:
        result = await _engine(session, settings).apply(plan_id, DISTRIBUTOR, "coordinator")
    assert (result["created"], result["failed"]) == (2, 0)

    async with db.sessionmaker() as session:
        exam = await ExamRepo(session).get("cs101-final")
        assert exam.status is ExamStatus.BUILT and exam.published_at is None  # not published
        roster = await ExamRepo(session).full_roster("cs101-final")
        waves = await ExamRepo(session).waves("cs101-final", "lab-a")
        packages = {p.lab_id: p for p in await PackageRepo(session).current_for_exam("cs101-final")}
    assert len(roster) == 7 and all(r.student_id.startswith("SIM-") for r in roster)
    assert all(r.password_hash and r.exam_password for r in roster)  # generated: none provided
    assert [w.scheduled_start.isoformat()[11:16] for w in waves] == ["07:00", "08:15"]
    assert exam.valid_from <= waves[0].scheduled_start < exam.valid_until

    header = verify_package(
        packages["lab-a"].data,
        distributor_key=DISTRIBUTOR.public(),
        lab_id="lab-a",
        now=exam.valid_from - timedelta(hours=1),
        max_bytes=10_000_000,
        min_kdf=KdfParams.interactive(),
    )
    meta = open_meta(header, LABS["lab-a"])
    assert [w.scheduled_start for w in meta.waves] == [w.scheduled_start for w in waves]

    async with db.sessionmaker() as session:  # again (e.g. after a failure): nothing doubles
        again = await _engine(session, settings).apply(plan_id, DISTRIBUTOR, "coordinator")
    assert again["created"] == 0 and {o["outcome"] for o in again["exams"]} == {"skipped"}
    async with db.sessionmaker() as session:
        audit = (await session.scalars(select(t.AuditEntry.action).order_by(t.AuditEntry.id))).all()
    assert [a.value for a in audit].count("exam_plan_applied") == 2

    async with db.sessionmaker() as session:
        name, data = await _engine(session, settings).schedule_xlsx(plan_id)
    assert name.endswith(".xlsx")
    wb = load_workbook(io.BytesIO(data))
    waves_sheet = list(wb["Waves"].iter_rows(values_only=True))
    students_sheet = list(wb["Students"].iter_rows(values_only=True))
    assert waves_sheet[0][:6] == ("exam_id", "title", "wave", "date", "start", "end")
    assert ("cs101-final", "CS101 Final", 1, "2026-12-20", "09:00", "10:00") in {
        r[:6] for r in waves_sheet
    }
    assert len(students_sheet) == 1 + 14  # 7 students in each of the two exams
    text = repr(students_sheet)
    assert not any(r.exam_password in text for r in roster)  # never passwords


async def test_only_plan_files_are_stored(db, settings) -> None:
    async with db.sessionmaker() as session:
        with pytest.raises(PlanError):
            await _engine(session, settings).upload("x.xlsx", b"nope", "coordinator")
    async with db.sessionmaker() as session:
        assert not (await session.scalars(select(t.ExamPlan))).all()


async def test_a_failed_build_leaves_a_draft_and_the_rest_carry_on(
    db, settings, ready, monkeypatch
) -> None:
    from distributor.controllers.exams import ExamController, ExamError

    real_build = ExamController.build_packages

    async def flaky(self, exam_id, keys, actor):
        if exam_id == "bad-one":
            raise ExamError(["the bank cannot fill the recipe"])
        return await real_build(self, exam_id, keys, actor)

    monkeypatch.setattr(ExamController, "build_packages", flaky)
    rows = [
        {**ROW, "exam_id": "bad-one"},
        {**ROW, "exam_id": "good-one", "date": date(2026, 12, 22)},
    ]
    plan_id = await _upload(db, settings, rows)
    async with db.sessionmaker() as session:
        result = await _engine(session, settings).apply(plan_id, DISTRIBUTOR, "coordinator")
    outcomes = {o["exam_id"]: o for o in result["exams"]}
    assert outcomes["bad-one"]["outcome"] == "failed" and outcomes["bad-one"]["stage"] == "build"
    assert (
        outcomes["bad-one"]["left_as_draft"] and "cannot fill" in outcomes["bad-one"]["problems"][0]
    )
    assert outcomes["good-one"]["outcome"] == "built"
    async with db.sessionmaker() as session:
        draft = await ExamRepo(session).get("bad-one")
        assert draft.status is ExamStatus.DRAFT
        assert len(await ExamRepo(session).full_roster("bad-one")) == 7  # fix, then build by hand
