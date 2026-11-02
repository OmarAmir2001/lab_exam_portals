"""Admin console -> Exam engine, through the web pages."""

import io
import re
from pathlib import Path

from distributor.enums import RosterSourceKind
from distributor.models import tables as t
from exam_core.keys import KeyRole
from exam_tools import keygen
from openpyxl import load_workbook

from tests.distributor.test_engine import ROW
from tests.distributor.test_engine_plan import _plan
from tests.distributor.test_exams_packages import RULES, _bank_and_recipe, _labs
from tests.distributor.test_web_admin import _admin, _flash
from tests.distributor.test_web_confirm import _coordinator


async def test_upload_check_create_and_download_the_schedule(db, settings, tmp_path: Path) -> None:
    keygen.generate_keys(KeyRole.DISTRIBUTOR, None, tmp_path / "dist")
    settings.DISTRIBUTOR_KEYS_PATH = tmp_path / "dist" / keygen.PRIVATE_KEYS_FILE
    settings.ROSTER_SOURCE = RosterSourceKind.SIMULATED
    settings.ROSTER_SIMULATED_STUDENTS = 9
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    admin = await _admin(db, settings)

    home = await admin.client.get("/admin/engine")
    assert home.status_code == 200 and "Simulated: synthetic students" in home.text
    template = await admin.client.get("/admin/engine/template.xlsx")
    assert "Exams" in load_workbook(io.BytesIO(template.content)).sheetnames

    bad = await admin.client.post(
        "/admin/engine",
        data={"csrf_token": admin.csrf},
        files={"plan": ("p.xlsx", _plan([{**ROW, "exam_id": "bad id!"}]), "application/x")},
    )
    assert bad.status_code == 400 and "row 2: exam_id" in bad.text

    uploaded = await admin.client.post(
        "/admin/engine",
        data={"csrf_token": admin.csrf},
        files={"plan": ("finals.xlsx", _plan([ROW]), "application/x")},
    )
    location = _flash(uploaded)
    assert "done=plan_checked" in location
    plan_url = location.split("?")[0]
    page = await admin.client.get(location)
    assert "Create and build 1 exam" in page.text and "cs101-final" in page.text
    assert "W1 09:00" in page.text and "W2 10:15" in page.text  # local times

    created = await admin.client.post(f"{plan_url}/apply", data={"csrf_token": admin.csrf})
    assert "done=plan_applied" in _flash(created)
    page = await admin.client.get(plan_url)
    assert "Built" in page.text and "Exists: skipped" in page.text
    assert "Create and build" not in page.text  # nothing left to create
    async with db.sessionmaker() as session:
        exam = await session.get(t.Exam, "cs101-final")
    assert exam.status.value == "built"

    schedule = await admin.client.get(f"{plan_url}/schedule.xlsx")
    assert schedule.headers["cache-control"] == "no-store"
    rows = list(load_workbook(io.BytesIO(schedule.content))["Students"].iter_rows(values_only=True))
    assert len(rows) == 1 + 9

    plans = await admin.client.get("/admin/engine")
    assert "finals.xlsx" in plans.text and "1 built" in plans.text
    audit = await admin.client.get("/admin/audit")
    assert "exam plan uploaded" in audit.text and "exam plan applied" in audit.text


async def test_no_source_says_how_to_set_it_up_and_doctors_cannot_see_it(db, settings) -> None:
    from tests.distributor.helpers import add_doctor, signed_in

    admin = await _coordinator(db, settings)
    page = await admin.client.get("/admin/engine")
    assert "No roster source is set up" in page.text and "DISTRIBUTOR_ROSTER_SOURCE" in page.text
    await add_doctor(db, settings, "dr.amal")
    doctor = await signed_in(db, settings, "dr.amal")
    assert (await doctor.client.get("/admin/engine")).status_code == 404
    missing = await admin.client.get("/admin/engine/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404
    assert re.search(r"Exam engine", page.text)
