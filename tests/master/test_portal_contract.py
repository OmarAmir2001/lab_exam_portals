"""The kiosk's contract: typed responses, question pictures, and the committed OpenAPI file."""

import json
from pathlib import Path

from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.web.portal_app import create_portal_app, portal_openapi
from master.web.portal_schemas import PaperView, PortalStatus

from tests.master.conftest import (
    LAB_ID,
    PICTURE,
    PICTURE_SHA,
    SEAT_ADDRESSES,
    client_for,
    make_package,
)

OPENAPI_FILE = Path(__file__).parents[2] / "apps" / "kiosk" / "openapi.json"


async def _started(env, seat: int = 1):
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    exam = ExamService(env.runtime)
    await exam.open_wave(package_id, 1, sealed.codes[1])
    await exam.check_in(package_id, "s1", seat=seat)
    portal = client_for(create_portal_app(env.runtime), SEAT_ADDRESSES[seat])
    return package_id, portal


async def test_status_tells_the_kiosk_what_its_header_shows(env) -> None:
    _, portal = await _started(env)
    status = PortalStatus.model_validate((await portal.get("/api/portal/status")).json())
    assert status.state == "checked_in"
    assert (status.exam_title, status.subject, status.lab_id) == ("CS101 Midterm", "CS101", LAB_ID)
    assert status.pc_address == SEAT_ADDRESSES[1] and status.duration_seconds


async def test_a_student_sees_only_their_own_papers_pictures(env) -> None:
    _, portal = await _started(env)
    url = f"/api/portal/images/{PICTURE_SHA}"
    assert (await portal.get(url)).status_code == 404  # not before Start

    await portal.post("/api/portal/start")
    paper = PaperView.model_validate((await portal.get("/api/portal/exam")).json())
    assert any(q.image == PICTURE_SHA for q in paper.questions)
    shown = await portal.get(url)
    assert shown.status_code == 200 and shown.content == PICTURE
    assert shown.headers["content-type"] == "image/png"
    assert "private" in shown.headers["cache-control"]

    other = client_for(create_portal_app(env.runtime), SEAT_ADDRESSES[2])
    assert (await other.get(url)).status_code == 404  # another seat, nobody writing
    assert (await portal.get("/api/portal/images/" + "0" * 64)).status_code == 404
    assert (await portal.get("/api/portal/images/NOTHEX")).json() == {"signal": "not_found"}

    await portal.post("/api/portal/submit")
    assert (await portal.get(url)).status_code == 404  # closed with the paper


async def test_the_committed_openapi_file_matches_the_api() -> None:
    expected = json.dumps(portal_openapi(), indent=2, sort_keys=True) + "\n"
    assert OPENAPI_FILE.read_text(encoding="utf-8") == expected, (
        "the portal API changed: run `npm run api -w apps/kiosk` and commit apps/kiosk/openapi.json"
    )


async def test_the_kiosk_page_explains_when_it_is_not_built(env, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("master.web.portal_app.KIOSK_DIR", tmp_path / "missing")
    page = await client_for(create_portal_app(env.runtime), SEAT_ADDRESSES[1]).get("/")
    assert page.status_code == 503 and "npm run build" in page.text
