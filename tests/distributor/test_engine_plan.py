"""The exam engine's pure parts: the plan file, splitting students over labs and waves, times."""

import io
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from distributor.controllers.engine import (
    PLAN_COLUMNS,
    PlanError,
    PlanRow,
    build_plan_template,
    exam_window,
    parse_plan,
    split_students,
    wave_starts,
)
from exam_core.limits import ImportLimits
from openpyxl import load_workbook

CAIRO = ZoneInfo("Africa/Cairo")


def _plan(rows: list[dict]) -> bytes:
    wb = load_workbook(io.BytesIO(build_plan_template(examples=False)))
    ws = wb["Exams"]
    for number, row in enumerate(rows, start=2):  # rows are pre-formatted: fill, don't append
        for col, name in enumerate(PLAN_COLUMNS, start=1):
            ws.cell(row=number, column=col, value=row.get(name))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


GOOD = {
    "exam_id": "cs101-final",
    "subject": "CS101",
    "recipe": "Midterm",
    "title": "CS101 Final",
    "date": date(2026, 12, 20),
    "first_wave_start": time(9, 0),
    "duration_minutes": 60,
    "labs": "lab-a, lab-b",
}


def test_a_filled_template_reads_back() -> None:
    rows = parse_plan(
        _plan(
            [
                GOOD,
                {
                    **GOOD,
                    "exam_id": "cs102-final",
                    "subject": "CS102",
                    "date": "2026-12-21",
                    "first_wave_start": "13:30",
                    "wave_gap_minutes": 90,
                    "course_code": "CS102-A",
                    "term": "2026-fall",
                },
            ]
        ),
        ImportLimits(),
    )
    first, second = rows
    assert first == PlanRow(
        row=2,
        exam_id="cs101-final",
        subject="CS101",
        recipe="Midterm",
        title="CS101 Final",
        date=date(2026, 12, 20),
        first_wave_start=time(9, 0),
        duration_minutes=60,
        wave_gap_minutes=75,
        labs=("lab-a", "lab-b"),
        course_code="CS101",
        term=None,
    )  # gap defaults to duration + 15; course defaults to the subject
    assert (second.date, second.first_wave_start, second.wave_gap_minutes) == (
        date(2026, 12, 21),
        time(13, 30),
        90,
    )
    assert (second.course_code, second.term) == ("CS102-A", "2026-fall")


def test_every_problem_is_reported_at_once_with_its_row() -> None:
    bad = [
        {**GOOD, "exam_id": "bad id!"},
        {**GOOD, "exam_id": "x2", "date": "20/12/2026"},
        {**GOOD, "exam_id": "x3", "duration_minutes": 0},
        {**GOOD, "exam_id": "x4", "labs": ""},
        {**GOOD, "exam_id": "x5", "wave_gap_minutes": 30},  # shorter than the exam
        {**GOOD},  # cs101-final twice
        {**GOOD},
    ]
    with pytest.raises(PlanError) as caught:
        parse_plan(_plan(bad), ImportLimits())
    text = "\n".join(caught.value.problems)
    for expected in (
        "row 2: exam_id",
        "row 3: date",
        "row 4: duration",
        "row 5: labs",
        "row 6: wave_gap_minutes",
        "row 8: exam cs101-final is listed twice",
    ):
        assert expected in text, expected


def test_only_plan_files_are_read() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(list(PLAN_COLUMNS))
    out = io.BytesIO()
    wb.save(out)
    with pytest.raises(PlanError, match="plan template"):
        parse_plan(out.getvalue(), ImportLimits())
    with pytest.raises(PlanError, match="no exams"):
        parse_plan(_plan([]), ImportLimits())
    with pytest.raises(PlanError):
        parse_plan(b"not a spreadsheet", ImportLimits())


def test_students_are_split_by_working_pcs_into_as_few_even_waves_as_possible() -> None:
    students = [f"s{i:03d}" for i in range(100)]
    split = split_students(students, [("lab-a", 48), ("lab-b", 24)])
    # 72 PCs: 2 waves; lab-a gets two-thirds; waves within a lab are even
    assert [len(w) for w in split["lab-a"]] == [34, 33]
    assert [len(w) for w in split["lab-b"]] == [17, 16]
    everyone = [s for waves in split.values() for wave in waves for s in wave]
    assert sorted(everyone) == students  # everyone once
    assert all(len(w) <= 48 for w in split["lab-a"]) and all(len(w) <= 24 for w in split["lab-b"])


def test_small_courses_and_edges() -> None:
    assert split_students(["a", "b"], [("lab-a", 48), ("lab-b", 24)]) == {
        "lab-a": [["a"]],
        "lab-b": [["b"]],
    }
    full = [f"s{i:02d}" for i in range(48)]
    assert split_students(full, [("lab-a", 48)]) == {"lab-a": [full]}
    with pytest.raises(ValueError, match="working PCs"):
        split_students(["a"], [("lab-a", 0)])
    for n in range(1, 200, 7):  # never over capacity, never more waves than needed
        split = split_students([f"s{i:03d}" for i in range(n)], [("a", 30), ("b", 17), ("c", 5)])
        waves = {len(w) for w in split.values()}
        assert waves == {-(-n // 52)} or (n < 3 and len(waves) == 1)
        assert all(
            len(w) <= cap
            for lab, cap in (("a", 30), ("b", 17), ("c", 5))
            for w in split.get(lab, [])
        )


def test_wave_times_and_the_package_window() -> None:
    row = parse_plan(_plan([GOOD]), ImportLimits())[0]
    starts = wave_starts(row, 3, CAIRO)
    assert [s.astimezone(CAIRO).strftime("%H:%M") for s in starts] == ["09:00", "10:15", "11:30"]
    assert starts[0].tzinfo is not None
    valid_from, valid_until = exam_window(row, starts, CAIRO)
    assert valid_from == datetime(2026, 12, 20, tzinfo=CAIRO).astimezone(UTC)
    assert valid_until >= starts[-1] + timedelta(minutes=60)
    late = wave_starts(PlanRow(**{**row.__dict__, "first_wave_start": time(22, 0)}), 3, CAIRO)
    _, until = exam_window(
        PlanRow(**{**row.__dict__, "first_wave_start": time(22, 0)}), late, CAIRO
    )
    assert until >= late[-1] + timedelta(minutes=60)  # waves running past midnight still fit


def test_a_new_plan_template_comes_filled_with_ten_examples_that_are_refused_as_they_are() -> None:
    from distributor.controllers.engine import PLAN_EXAMPLES

    template = build_plan_template()
    ws = load_workbook(io.BytesIO(template))["Exams"]
    rows = [r for r in ws.iter_rows(min_row=2, values_only=True) if any(r)]
    assert len(rows) == 10
    assert all(ws.cell(row=n, column=1).comment.text.startswith("EXAMPLE:") for n in range(2, 12))
    with pytest.raises(PlanError) as caught:  # uploaded without replacing the examples
        parse_plan(template, ImportLimits())
    assert len(caught.value.problems) == 10
    assert "row 2: this is the template's example" in caught.value.problems[0]

    edited = [{**row, "title": "My " + row["title"]} for row, _ in PLAN_EXAMPLES]
    assert len(parse_plan(_plan(edited), ImportLimits())) == 10  # each a valid row once edited
    same_id_and_title = {**PLAN_EXAMPLES[0][0], "date": date(2026, 11, 15)}  # a real exam
    assert len(parse_plan(_plan([same_id_and_title]), ImportLimits())) == 1
