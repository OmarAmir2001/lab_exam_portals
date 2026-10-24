"""Exams end to end at the distributor: labs, rosters, waves, per-lab sealed packages."""

import io
import re
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from distributor.controllers.banks import BankController, UploadFiles
from distributor.controllers.exams import ExamController, ExamError, parse_roster
from distributor.controllers.labs import LabController, LabError
from distributor.controllers.recipes import RecipeController
from distributor.models.repositories import ExamRepo, SubjectRepo, UserRepo
from exam_core.enums import QuestionType
from exam_core.keys import KeyRole, generate_key_bundle
from exam_core.limits import ImportLimits
from exam_core.package import open_meta, open_pool, verify_package
from exam_core.recipe import Recipe, RecipeRule
from exam_core.student_auth import verify_exam_password
from exam_core.wavecode import KdfParams

from tests.distributor.helpers import add_doctor, roster_xlsx, sample_upload

DISTRIBUTOR = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
LABS = {lab: generate_key_bundle(KeyRole.LAB_MASTER, lab) for lab in ("lab-a", "lab-b")}
FROM = datetime(2026, 11, 1, 8, tzinfo=UTC)


async def _bank_and_recipe(db, settings, rules: tuple[RecipeRule, ...]) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    async with db.sessionmaker() as session:
        subject = await SubjectRepo(session).by_code("CS101")
        user = await UserRepo(session).by_username("dr.amal")
    async with db.sessionmaker() as session:
        banks = BankController(session, settings)
        upload = await banks.create_upload(
            subject, user, UploadFiles("bank.xlsx", sample_upload(per_chapter=12), None)
        )
        await banks.approve(subject, upload.id, user)
    async with db.sessionmaker() as session:
        recipes = RecipeController(session, settings)
        recipe = await recipes.save(subject, user, "Midterm", Recipe(rules=rules))
        await recipes.approve(subject, recipe.id, user)


async def _labs(db, *, enroll: bool = True, seats: int = 2) -> None:
    for lab_id, keys in LABS.items():
        async with db.sessionmaker() as session:
            labs = LabController(session)
            await labs.save_lab(lab_id, lab_id.upper(), seats, "test")
            if enroll:
                public = keys.public()
                await labs.enroll(
                    public, public.signing_fingerprint, public.encryption_fingerprint, "test"
                )


async def _exam(db, settings) -> None:
    async with db.sessionmaker() as session:
        await ExamController(session, settings).create(
            exam_id="cs101-mid",
            subject_code="CS101",
            recipe_name="Midterm",
            title="CS101 Midterm",
            duration_seconds=900,
            valid_from=FROM,
            valid_until=FROM + timedelta(days=2),
            lab_ids=list(LABS),
        )
    rosters = {
        "lab-a": [
            ("2026001", "طالب أول", None),
            ("2026002", "Student Two", None),
            ("2026003", "Student Three", None),
        ],
        "lab-b": [("2026101", "Student B1", 1), ("2026102", "Student B2", 1)],
    }
    for lab_id, rows in rosters.items():
        async with db.sessionmaker() as session:
            await ExamController(session, settings).import_roster(
                "cs101-mid", lab_id, roster_xlsx(rows), "test"
            )


RULES = (
    RecipeRule(type=QuestionType.MCQ, count=3),
    RecipeRule(type=QuestionType.TRUE_FALSE, chapter=1, count=1),
)


async def test_build_publish_and_open_per_lab(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)

    async with db.sessionmaker() as session:
        report = await ExamController(session, settings).build_packages(
            "cs101-mid", DISTRIBUTOR, "test"
        )
    assert {lab.lab_id for lab in report.labs} == set(LABS)
    lab_a = next(lab for lab in report.labs if lab.lab_id == "lab-a")
    assert (lab_a.students, lab_a.waves) == (3, 2)  # 2 seats: 3 students -> 2 waves

    async with db.sessionmaker() as session:
        controller = ExamController(session, settings)
        assert await controller.publish("cs101-mid", "test") == 2
        codes = await controller.wave_codes("cs101-mid", "test")
    from distributor.models.repositories import PackageRepo

    async with db.sessionmaker() as session:
        packages = {p.lab_id: p for p in await PackageRepo(session).current_for_exam("cs101-mid")}

    pools = {}
    for lab_id, keys in LABS.items():
        header = verify_package(
            packages[lab_id].data,
            distributor_key=DISTRIBUTOR.public(),
            lab_id=lab_id,
            now=FROM - timedelta(days=1),
            max_bytes=10_000_000,
            min_kdf=KdfParams.interactive(),
        )
        meta = open_meta(header, keys)
        assert meta.exam_title == "CS101 Midterm" and meta.duration_seconds == 900
        code = next(c for lab, wave, c in codes if lab == lab_id and wave == 1)
        pool = open_pool(header, keys, 1, code)
        assert "correct" not in pool.model_dump_json()  # no answer keys in a lab
        assert {e.rule_index for e in pool.entries} == {0, 1}
        pools[lab_id] = pool
    a = {e.question.id for e in pools["lab-a"].entries}
    b = {e.question.id for e in pools["lab-b"].entries}
    assert a != b  # different pool per lab

    first = {lab.package_id for lab in report.labs}
    async with db.sessionmaker() as session:
        again = await ExamController(session, settings).build_packages(
            "cs101-mid", DISTRIBUTOR, "t"
        )
    assert first.isdisjoint({lab.package_id for lab in again.labs})  # rebuild supersedes


async def test_thin_bank_warns_and_impossible_recipe_fails(db, settings) -> None:
    thin = (RecipeRule(type=QuestionType.WORD_BANK, chapter=1, count=2),)  # 2 in the bank
    await _bank_and_recipe(db, settings, thin)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        report = await ExamController(session, settings).build_packages(
            "cs101-mid", DISTRIBUTOR, "t"
        )
    warnings = [w.code.value for lab in report.labs for w in lab.warnings]
    assert "same_questions_every_lab" in warnings
    assert report.overlap_warnings  # both labs got the same two questions


async def test_build_refuses_unenrolled_labs_and_missing_rosters(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db, enroll=False)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).create(
            exam_id="e1",
            subject_code="CS101",
            recipe_name="Midterm",
            title="t",
            duration_seconds=600,
            valid_from=FROM,
            valid_until=FROM + timedelta(days=1),
            lab_ids=["lab-a"],
        )
    async with db.sessionmaker() as session:
        with pytest.raises(ExamError) as exc:
            await ExamController(session, settings).build_packages("e1", DISTRIBUTOR, "t")
    assert exc.value.problems == ["lab lab-a is not enrolled", "lab lab-a has no roster"]


@pytest.mark.parametrize(
    "rows, problem",
    [
        ([("2026001", "A", None), ("2026001", "B", None)], "listed twice"),
        ([("bad id!", "A", None)], "student_id must be"),
        ([("2026001", "", None)], "name is required"),
        ([("2026001", "A", 1), ("2026002", "B", None)], "for every student, or for none"),
        ([("2026001", "A", 1), ("2026002", "B", 1), ("2026003", "C", 1)], "more students than"),
    ],
)
async def test_roster_problems_are_reported(db, settings, rows, problem) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).create(
            exam_id="e1",
            subject_code="CS101",
            recipe_name="Midterm",
            title="t",
            duration_seconds=600,
            valid_from=FROM,
            valid_until=FROM + timedelta(days=1),
            lab_ids=["lab-a"],
        )
    async with db.sessionmaker() as session:
        with pytest.raises(ExamError, match=problem):
            await ExamController(session, settings).import_roster(
                "e1", "lab-a", roster_xlsx(rows), "t"
            )


async def test_a_student_cannot_be_in_two_labs(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        with pytest.raises(ExamError, match="another lab"):
            await ExamController(session, settings).import_roster(
                "cs101-mid", "lab-b", roster_xlsx([("2026001", "Dup", 1)]), "t"
            )


async def test_reimporting_a_roster_keeps_wave_codes(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        before = await ExamController(session, settings).wave_codes("cs101-mid", "t")
    async with db.sessionmaker() as session:
        await ExamController(session, settings).import_roster(
            "cs101-mid", "lab-b", roster_xlsx([("2026101", "B1", 1), ("2026103", "B3", 1)]), "t"
        )
    async with db.sessionmaker() as session:
        after = await ExamController(session, settings).wave_codes("cs101-mid", "t")
    assert before == after


async def test_students_get_exam_passwords_that_travel_only_as_hashes(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    provided = "Sun-Flower 7"  # made up here, as if from the roster source
    async with db.sessionmaker() as session:
        await ExamController(session, settings).import_roster(
            "cs101-mid",
            "lab-b",
            roster_xlsx([("2026101", "B1", 1, provided), ("2026102", "B2", 1, None)]),
            "t",
        )
    async with db.sessionmaker() as session:
        controller = ExamController(session, settings)
        _, first = await controller.student_passwords_csv("cs101-mid", "t")
        report = await controller.build_packages("cs101-mid", DISTRIBUTOR, "t")
    text = first.decode("utf-8-sig")
    assert first.startswith(b"\xef\xbb\xbf") and provided not in text
    rows = {line.split(",")[0]: line.split(",")[-1] for line in text.splitlines()[1:]}
    assert len(rows) == 5 and rows["2026101"].startswith("(the student's password")
    generated = rows["2026102"]
    assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", generated)

    from distributor.models.repositories import PackageRepo

    lab_b = next(lab for lab in report.labs if lab.lab_id == "lab-b")
    async with db.sessionmaker() as session:
        package = next(
            p
            for p in await PackageRepo(session).current_for_exam("cs101-mid")
            if p.lab_id == "lab-b"
        )
    header = verify_package(
        package.data,
        distributor_key=DISTRIBUTOR.public(),
        lab_id="lab-b",
        now=FROM - timedelta(days=1),
        max_bytes=10_000_000,
        min_kdf=KdfParams.interactive(),
    )
    assert header.package_id == lab_b.package_id
    hashes = {r.student_id: r.password_hash for r in open_meta(header, LABS["lab-b"]).roster}
    assert verify_exam_password(hashes["2026101"], provided)
    assert verify_exam_password(hashes["2026102"], generated.lower())
    assert generated not in package.data.decode("latin-1")

    async with db.sessionmaker() as session:  # importing again keeps handed-out passwords
        await ExamController(session, settings).import_roster(
            "cs101-mid",
            "lab-b",
            roster_xlsx([("2026101", "B1", 1, provided), ("2026102", "B2", 1, None)]),
            "t",
        )
    async with db.sessionmaker() as session:
        _, again = await ExamController(session, settings).student_passwords_csv("cs101-mid", "t")
    assert generated in again.decode("utf-8-sig")


async def test_enrollment_rules(db, settings) -> None:
    await _labs(db, enroll=False)
    keys = LABS["lab-a"].public()
    async with db.sessionmaker() as session:
        labs = LabController(session)
        with pytest.raises(LabError, match="fingerprints"):
            await labs.enroll(keys, keys.encryption_fingerprint, keys.signing_fingerprint, "t")
        assert await labs.enroll(keys, keys.signing_fingerprint, keys.encryption_fingerprint, "t")
        assert not await labs.enroll(
            keys, keys.signing_fingerprint, keys.encryption_fingerprint, "t"
        )
        other = generate_key_bundle(KeyRole.LAB_MASTER, "lab-a").public()
        with pytest.raises(LabError, match="revoke it first"):
            await labs.enroll(other, other.signing_fingerprint, other.encryption_fingerprint, "t")
        assert await labs.revoke("lab-a", "t") == 1
        assert await labs.enroll(
            other, other.signing_fingerprint, other.encryption_fingerprint, "t"
        )


def _with_extra_entry(xlsx: bytes, name: str, data: bytes) -> bytes:
    """The same workbook with one more file inside its zip (built at test time)."""
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(xlsx)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for item in source.infolist():
            target.writestr(item, source.read(item))
        target.writestr(name, data)
    return out.getvalue()


def test_roster_files_get_the_same_container_checks_as_question_files() -> None:
    limits = ImportLimits()
    good = roster_xlsx([("2026001", "A", 1)])
    assert [r.student_id for r in parse_roster(good, limits)] == ["2026001"]

    bomb = _with_extra_entry(
        good, "xl/media/padding.bin", bytes(limits.xlsx_max_uncompressed_bytes + 1)
    )
    assert len(bomb) < limits.xlsx_max_bytes  # small on disk, huge unpacked
    with pytest.raises(ExamError, match="too large when unpacked"):
        parse_roster(bomb, limits)

    macros = _with_extra_entry(good, "xl/vbaProject.bin", b"\x00")
    with pytest.raises(ExamError, match="macros"):
        parse_roster(macros, limits)

    with pytest.raises(ExamError, match="not an Excel"):
        parse_roster(b"PK\x03\x04 not really a zip", limits)


async def test_removing_a_lab_deletes_it_or_keeps_it_for_history(db, settings) -> None:
    from distributor.controllers.labs import RemoveOutcome
    from distributor.models import tables as t
    from distributor.models.repositories import LabRepo

    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        await LabController(session).save_lab("lab-c", "Never used", 10, "t")
    async with db.sessionmaker() as session:
        assert await LabController(session).remove("lab-c", "t") is RemoveOutcome.DELETED
    async with db.sessionmaker() as session:
        assert await LabRepo(session).get("lab-c") is None

    async with db.sessionmaker() as session:  # an exam still in use includes it
        with pytest.raises(LabError, match="cs101-mid"):
            await LabController(session).remove("lab-b", "t")

    async with db.sessionmaker() as session, session.begin():  # the exam is over and archived
        (await session.get(t.Exam, "cs101-mid")).archived_at = FROM
    async with db.sessionmaker() as session:
        outcome = await LabController(session).remove("lab-b", "t")
    assert outcome is RemoveOutcome.KEPT_FOR_HISTORY
    async with db.sessionmaker() as session:
        labs = LabRepo(session)
        lab = await labs.get("lab-b")
        assert lab.removed_at is not None and await labs.active_enrollment("lab-b") is None
        assert "lab-b" in await ExamRepo(session).lab_ids("cs101-mid")  # history intact

    async with db.sessionmaker() as session:  # offered for nothing new
        with pytest.raises(ExamError, match="no lab"):
            await ExamController(session, settings).create(
                exam_id="cs101-new",
                subject_code="CS101",
                recipe_name="Midterm",
                title="New",
                duration_seconds=900,
                valid_from=FROM,
                valid_until=FROM + timedelta(days=1),
                lab_ids=["lab-b"],
            )
    async with db.sessionmaker() as session:
        with pytest.raises(LabError, match="restore"):
            await LabController(session).save_lab("lab-b", "Again", 5, "t")
    async with db.sessionmaker() as session:
        public = LABS["lab-b"].public()
        with pytest.raises(LabError, match="does not exist"):
            await LabController(session).enroll(
                public, public.signing_fingerprint, public.encryption_fingerprint, "t"
            )

    async with db.sessionmaker() as session:
        await LabController(session).restore("lab-b", "t")
        await LabController(session).restore("lab-b", "t")  # safe to repeat
    async with db.sessionmaker() as session:
        assert (await LabRepo(session).get("lab-b")).removed_at is None


def test_the_roster_template_has_ten_explained_examples_that_are_never_imported() -> None:
    from distributor.controllers.roster_template import (
        EXAMPLE_SHEET,
        ROSTER_EXAMPLES,
        build_roster_template,
    )
    from openpyxl import load_workbook

    template = build_roster_template()
    wb = load_workbook(io.BytesIO(template))
    assert wb.sheetnames[0] == "Roster"  # the importer reads the first sheet only
    rows = list(wb[EXAMPLE_SHEET].iter_rows(values_only=True))
    assert rows[0][-1] == "What this row shows" and len(rows) == 11
    with pytest.raises(ExamError, match="no students"):
        parse_roster(template, ImportLimits())

    roster = wb["Roster"]  # copied to the Roster sheet, every example is a valid row
    for number, (row, _) in enumerate(ROSTER_EXAMPLES, start=2):
        for col, name in enumerate(("student_id", "name", "wave", "password"), start=1):
            roster.cell(row=number, column=col, value=row.get(name))
    out = io.BytesIO()
    wb.save(out)
    parsed = parse_roster(out.getvalue(), ImportLimits())
    assert len(parsed) == 10 and parsed[2].student_id == "0026003"
    assert {r.wave for r in parsed} == {1, 2, 3}
    assert [r.password for r in parsed if r.password] == ["Sun-Flower 7", "k4rim-2026"]
