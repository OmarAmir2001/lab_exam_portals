"""The coordinator's calendar: every lab's waves on a week grid, filterable by lab."""

from tests.distributor.helpers import add_doctor, signed_in
from tests.distributor.test_exams_packages import FROM
from tests.distributor.test_sync_api import _published
from tests.distributor.test_web_admin import _admin


async def test_the_week_shows_every_labs_waves_and_a_lab_can_be_picked(db, settings) -> None:
    await _published(db, settings)
    admin = await _admin(db, settings)
    week = FROM.astimezone(settings.zone).date().isoformat()
    page = await admin.client.get(f"/admin/calendar?week={week}")
    assert page.status_code == 200
    assert "CS101 Midterm" in page.text
    assert "lab-a · wave 1" in page.text and "lab-b · wave 1" in page.text
    assert 'href="/admin/exams/cs101-mid"' in page.text
    assert 'aria-current="page"' in page.text.split("Calendar</a>")[0][-400:]  # in the sidebar

    only_b = await admin.client.get(f"/admin/calendar?week={week}&lab=lab-b")
    assert "lab-b · wave 1" in only_b.text and "lab-a · wave 1" not in only_b.text

    empty = await admin.client.get("/admin/calendar?week=2030-01-05")
    assert "No waves this week." in empty.text


async def test_doctors_have_no_calendar_of_all_labs(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    assert (await doctor.client.get("/admin/calendar")).status_code == 404
