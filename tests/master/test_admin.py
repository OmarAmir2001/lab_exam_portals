"""The proctor's admin port: only the proctor station, CSRF on every form, the main actions."""

import re

from master.controllers.packages import PackageImporter
from master.web.admin_app import create_admin_app

from tests.master.conftest import SEAT_ADDRESSES, client_for, make_package, proctor_client

CSRF = re.compile(r'<meta name="csrf-token" content="([^"]+)">')


async def _admin(env):
    client = await proctor_client(env.runtime)
    page = await client.get("/")
    return client, CSRF.search(page.text)[1], page


async def test_only_the_proctor_station_gets_in(env) -> None:
    app = create_admin_app(env.runtime)
    student_pc = client_for(app, SEAT_ADDRESSES[1])
    assert (await student_pc.get("/")).status_code == 403
    _, _, page = await _admin(env)
    assert page.status_code == 200 and "No exam yet" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]


async def test_forms_need_the_csrf_token_and_same_origin(env) -> None:
    client, token, _ = await _admin(env)
    no_token = await client.post("/backup")
    assert no_token.status_code == 303 and "error=csrf_failed" in no_token.headers["location"]
    cross = await client.post(
        "/backup", data={"csrf_token": token}, headers={"origin": "http://evil.example"}
    )
    assert cross.status_code == 403
    opaque = await client.post("/backup", data={"csrf_token": token}, headers={"origin": "null"})
    assert opaque.status_code == 403
    ok = await client.post("/backup", data={"csrf_token": token})
    assert ok.status_code == 303 and "done=ok" in ok.headers["location"]
    browser = await client.post(
        "/backup", data={"csrf_token": token}, headers={"origin": "http://master"}
    )
    assert browser.status_code == 303 and "done=ok" in browser.headers["location"]
    assert list(env.settings.backup_dir.glob("master-*.db"))


async def test_pages_let_browsers_send_their_real_origin(env) -> None:
    """With "no-referrer", Chromium posts forms with "Origin: null" and every proctor form
    failed with 403 in a real browser (owner report). "same-origin" keeps the real Origin."""
    _, _, page = await _admin(env)
    assert page.headers["referrer-policy"] == "same-origin"


async def test_open_wave_and_check_in_from_the_dashboard(env) -> None:
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    client, token, _ = await _admin(env)
    wrong = await client.post(
        "/waves/open",
        data={"csrf_token": token, "package_id": package_id, "wave": 1, "code": sealed.codes[2]},
    )
    assert "error=wave_code_wrong" in wrong.headers["location"]
    opened = await client.post(
        "/waves/open",
        data={"csrf_token": token, "package_id": package_id, "wave": 1, "code": sealed.codes[1]},
    )
    assert "done=ok" in opened.headers["location"]
    checked = await client.post(
        "/checkin",
        data={"csrf_token": token, "package_id": package_id, "student_id": "s1", "seat": ""},
    )
    assert "done=ok" in checked.headers["location"]
    unknown = await client.post(
        "/checkin",
        data={"csrf_token": token, "package_id": package_id, "student_id": "zz", "seat": ""},
    )
    assert "error=not_on_roster" in unknown.headers["location"]
    page = await client.get("/")
    assert f'hx-get="/live/{package_id}/1"' in page.text  # only the people table refreshes
    live = await client.get(f"/live/{package_id}/1")
    assert "طالب أول" in live.text and "checked in" in live.text
    assert "<form" not in live.text  # what the proctor is typing is never replaced
    assert (await client.get(f"/live/{package_id}/9")).status_code == 303
    page = await client.get("/?error=not_on_roster")
    assert "Not on the roster" in page.text


def _fake_exam(exam_id: str, valid_from, waves: list[tuple[int, str, object]], planned=None):
    from types import SimpleNamespace as N

    return {
        "package": N(package_id=f"p-{exam_id}", exam_id=exam_id, valid_from=valid_from),
        "meta": N(waves=[N(number=n, scheduled_start=(planned or {}).get(n)) for n, _, _ in waves]),
        "waves": [
            {"wave": N(number=n, state=N(value=state), opened_at=opened)}
            for n, state, opened in waves
        ],
    }


def test_waves_are_grouped_by_local_day_and_finished_past_days_fold() -> None:
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    from master.web.admin_app import wave_days

    cairo = ZoneInfo("Africa/Cairo")
    now = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)  # Tue 3 Nov, 10:00 in Cairo
    day = timedelta(days=1)
    exams = [
        _fake_exam("old", now - 2 * day, [(1, "acknowledged", now - 2 * day)]),
        _fake_exam("late", now - day, [(1, "sealed", now - day), (2, "closing", now - day)]),
        _fake_exam(
            "today",
            now - timedelta(hours=9),
            [(1, "open", now), (2, "scheduled", None)],
            planned={2: now + timedelta(hours=1)},
        ),
        _fake_exam("next", now + day, [(1, "scheduled", None)]),
    ]
    days = wave_days(exams, cairo, now)
    labels = [d["label"] for d in days]
    assert labels == [
        "Sun 01 Nov 2026",
        "Yesterday · Mon 02 Nov",
        "Today · Tue 03 Nov",
        "Tomorrow · Wed 04 Nov",
    ]
    assert [d["past"] for d in days] == [
        True,
        False,
        False,
        False,
    ]  # yesterday still has a wave closing
    today = days[2]
    assert today["today"] and [
        (i["exam"]["package"].exam_id, i["time"]) for i in today["entries"]
    ] == [
        ("today", "10:00"),
        ("today", "11:00"),
    ]
    assert days[3]["entries"][0]["time"] is None  # no planned time: only its day is known


async def test_the_proctor_screen_says_which_day_it_is_in_local_time(env) -> None:
    await PackageImporter(env.runtime).import_package(make_package().data)
    client, _, page = await _admin(env)
    # T0 is Sun 1 Nov 2026, 09:00 UTC = 11:00 in Cairo
    assert "11:00:00" in page.text and "UTC" not in page.text
    assert "CS101 Midterm</bdi> · wave 1" in page.text  # the wave page is about one wave
    assert "Distributor link" not in page.text  # that has its own page
    schedule = await client.get("/schedule")
    assert "Today · Sun 01 Nov" in schedule.text
    assert "Go to wave" in schedule.text
    system = await client.get("/system")
    assert "Distributor link" in system.text and "Back up the database now" in system.text
    env.clock.advance(3 * 24 * 3600)
    expired = await client.get("/schedule")  # the 12-hour proctor session has ended
    assert expired.status_code == 303 and expired.headers["location"].startswith("/login")
    client = await proctor_client(env.runtime)
    later = await client.get("/schedule")
    assert "No waves today" in later.text and "Sun 01 Nov 2026" in later.text
    assert "wave 1" in (await client.get("/")).text  # the day badge: not today


async def test_the_calendar_shows_this_labs_waves_by_week(env) -> None:
    from master.controllers.packages import PackageImporter

    from tests.master.conftest import T0, make_package, proctor_client

    package_id = (await PackageImporter(env.runtime).import_package(make_package().data)).package_id
    client = await proctor_client(env.runtime)
    page = await client.get(f"/calendar?week={T0.date().isoformat()}")
    assert page.status_code == 200
    assert "CS101 Midterm" in page.text and f'href="/?w={package_id}:1"' in page.text
    assert "Wave 2 · 1 students" in page.text  # the test roster's wave 2
