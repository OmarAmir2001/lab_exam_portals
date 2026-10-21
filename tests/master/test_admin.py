"""The proctor's admin port: only the proctor station, CSRF on every form, the main actions."""

import re

from master.controllers.packages import PackageImporter
from master.web.admin_app import create_admin_app

from tests.master.conftest import PROCTOR, SEAT_ADDRESSES, client_for, make_package

CSRF = re.compile(r'<meta name="csrf-token" content="([^"]+)">')


async def _admin(env):
    app = create_admin_app(env.runtime)
    client = client_for(app, PROCTOR)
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
