"""Roster sources: the simulated one (until the real API exists) and the HTTP client written to
docs/ROSTER_API.md. Every answer is checked like a roster file before it is used."""

import json

import httpx
import pytest
from distributor.controllers.roster_source import (
    HttpRosterSource,
    RosterSourceError,
    SimulatedRosterSource,
)

TOKEN = "test-token-made-up"


def test_the_simulated_source_is_stable_and_clearly_synthetic() -> None:
    source = SimulatedRosterSource(students_per_course=40)
    first = source.students_sync("CS101")
    assert first == source.students_sync("CS101")  # same course, same students
    assert len(first) == 40 and len({s.student_id for s in first}) == 40
    assert all(s.student_id.startswith("SIM") and s.password is None for s in first)
    other = {s.student_id for s in source.students_sync("CS102")}
    assert other.isdisjoint({s.student_id for s in first})


def _api(pages: dict[int, dict], seen: list[httpx.Request] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized"})
        page = int(request.url.params.get("page", "1"))
        if page not in pages:
            return httpx.Response(404, json={"error": "course_not_found"})
        return httpx.Response(200, json=pages[page])

    return httpx.MockTransport(handler)


def _source(transport: httpx.MockTransport, token: str = TOKEN) -> HttpRosterSource:
    return HttpRosterSource("https://roster.example/api/v1", token, timeout=5, transport=transport)


def _page(students: list[dict], next_page: int | None = None) -> dict:
    return {
        "format_version": 1,
        "course_code": "CS101",
        "students": students,
        "next_page": next_page,
    }


async def test_the_http_source_follows_pages_and_sends_its_token() -> None:
    seen: list[httpx.Request] = []
    transport = _api(
        {
            1: _page([{"student_id": "2026001", "name": "طالب أول"}], next_page=2),
            2: _page([{"student_id": "2026002", "name": "Student Two", "password": "Sun 7"}]),
        },
        seen,
    )
    students = await _source(transport).students("CS101", term="2026-fall")
    assert [(s.student_id, s.password) for s in students] == [
        ("2026001", None),
        ("2026002", "Sun 7"),
    ]
    assert seen[0].url.path == "/api/v1/courses/CS101/students"
    assert seen[0].url.params["term"] == "2026-fall"


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (_page([{"student_id": "bad id!", "name": "X"}]), "student_id"),
        (_page([{"student_id": "1", "name": ""}]), "name"),
        (_page([{"student_id": "1", "name": "A"}, {"student_id": "1", "name": "B"}]), "twice"),
        ({**_page([]), "format_version": 9}, "format_version"),
        ({**_page([]), "course_code": "OTHER"}, "another course"),
        (_page([]), "no students"),
    ],
)
async def test_bad_answers_are_refused_with_a_plain_reason(answer: dict, problem: str) -> None:
    with pytest.raises(RosterSourceError, match=problem):
        await _source(_api({1: answer})).students("CS101")


async def test_failures_say_what_to_tell_the_provider() -> None:
    with pytest.raises(RosterSourceError, match="token"):
        await _source(_api({1: _page([])}), token="wrong").students("CS101")
    with pytest.raises(RosterSourceError, match="no course CS999"):
        await _source(_api({})).students("CS999")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(RosterSourceError, match="cannot reach"):
        await _source(httpx.MockTransport(down)).students("CS101")

    def not_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>login</html>")

    with pytest.raises(RosterSourceError, match="not JSON"):
        await _source(httpx.MockTransport(not_json)).students("CS101")


async def test_endless_paging_is_cut_off() -> None:
    def forever(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        student = {"student_id": f"s{page}", "name": "N"}
        return httpx.Response(200, content=json.dumps(_page([student], next_page=page + 1)))

    with pytest.raises(RosterSourceError, match="pages"):
        await _source(httpx.MockTransport(forever)).students("CS101")


def test_settings_require_https_and_a_token_for_the_api(settings) -> None:
    from distributor.enums import RosterSourceKind
    from distributor.settings import Settings
    from pydantic import ValidationError

    base = settings.model_dump()
    with pytest.raises(ValidationError, match="ROSTER_API_TOKEN"):
        Settings(**{**base, "ROSTER_SOURCE": "http", "ROSTER_API_URL": "https://x.example"})
    with pytest.raises(ValidationError, match="https"):
        Settings(
            **{
                **base,
                "ROSTER_SOURCE": "http",
                "ROSTER_API_URL": "http://sis.example/api",
                "ROSTER_API_TOKEN": TOKEN,
            }
        )
    ok = Settings(
        **{
            **base,
            "ROSTER_SOURCE": "http",
            "ROSTER_API_URL": "https://x",
            "ROSTER_API_TOKEN": TOKEN,
        }
    )
    assert ok.ROSTER_SOURCE is RosterSourceKind.HTTP


async def test_an_oversized_page_is_cut_off_while_reading() -> None:
    def huge(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"[" + b" " * (6 * 1024 * 1024) + b"]")

    with pytest.raises(RosterSourceError, match="larger than 5 MB"):
        await _source(httpx.MockTransport(huge)).students("CS101")
