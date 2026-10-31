"""The proctor screen needs a signed-in proctor: a JWT cookie naming a live session, and that
session's own form token."""

import re
from datetime import timedelta

import pytest
from argon2 import PasswordHasher
from exam_core.tokens import TokenSigner
from httpx import ASGITransport, AsyncClient
from master.controllers.packages import PackageImporter
from master.controllers.proctors import ProctorService, SyncedProctor, parse_proctor_list
from master.models import tables as t
from master.web.admin_app import PROCTOR_COOKIE, create_admin_app
from sqlalchemy import select

from tests.master.conftest import (
    LAB_ID,
    PROCTOR,
    PROCTOR_PASSWORD,
    PROCTOR_USER,
    make_package,
    proctor_client,
)

CSRF = re.compile(r'<meta name="csrf-token" content="([^"]+)">')


def _anonymous(env) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=create_admin_app(env.runtime), client=(PROCTOR, 40000)),
        base_url="https://master",
    )


async def test_every_page_needs_a_signed_in_proctor(env) -> None:
    client = _anonymous(env)
    for path in ("/", "/schedule", "/pcs", "/system"):
        page = await client.get(path)
        assert page.status_code == 303 and page.headers["location"] == f"/login?next=%2F{path[1:]}"
    live = await client.get("/live/x/1", headers={"HX-Request": "true"})
    assert live.status_code == 204 and live.headers["HX-Redirect"].startswith("/login")
    assert (
        await client.post("/waves/close", data={"package_id": "x", "wave": "1"})
    ).status_code == 303
    assert (await client.get("/login")).status_code == 200  # the sign-in page itself is open
    assert (await client.get("/api/v1/health")).status_code == 200


async def test_wrong_username_and_password_look_the_same_and_guessing_is_locked(env) -> None:
    await ProctorService(env.runtime).add_local(PROCTOR_USER, "Test Proctor", PROCTOR_PASSWORD)
    client = _anonymous(env)
    a = await client.post("/login", data={"username": PROCTOR_USER, "password": "wrong-one-x"})
    b = await client.post("/login", data={"username": "nobody", "password": PROCTOR_PASSWORD})
    assert a.status_code == b.status_code == 401
    assert "match a proctor of this lab" in a.text and "match a proctor of this lab" in b.text
    for _ in range(env.settings.PROCTOR_LOGIN_MAX_FAILURES):
        await client.post("/login", data={"username": PROCTOR_USER, "password": "guess-guess"})
    locked = await client.post(
        "/login", data={"username": PROCTOR_USER, "password": PROCTOR_PASSWORD}
    )
    assert locked.status_code == 429 and "Too many wrong tries" in locked.text
    env.clock.advance(env.settings.PROCTOR_LOGIN_WINDOW_MINUTES * 60 + 1)
    ok = await client.post("/login", data={"username": PROCTOR_USER, "password": PROCTOR_PASSWORD})
    assert ok.status_code == 303
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie


async def test_after_sign_in_it_goes_back_only_to_our_own_pages(env) -> None:
    await ProctorService(env.runtime).add_local(PROCTOR_USER, "Test Proctor", PROCTOR_PASSWORD)
    for target, expected in (("/pcs", "/pcs"), ("//evil.example", "/"), ("https://evil", "/")):
        response = await _anonymous(env).post(
            "/login",
            data={"username": PROCTOR_USER, "password": PROCTOR_PASSWORD, "next": target},
        )
        assert response.headers["location"] == expected, target


async def test_actions_are_recorded_with_the_proctor_and_need_this_sessions_token(env) -> None:
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    client = await proctor_client(env.runtime)
    other = await proctor_client(env.runtime)  # a second sign-in: its own form token
    token = CSRF.search((await client.get("/")).text)[1]
    other_token = CSRF.search((await other.get("/")).text)[1]
    assert token != other_token
    refused = await client.post(
        "/waves/open",
        data={
            "csrf_token": other_token,
            "package_id": package_id,
            "wave": "1",
            "code": sealed.codes[1],
        },
    )
    assert "error=csrf_failed" in refused.headers["location"]
    opened = await client.post(
        "/waves/open",
        data={"csrf_token": token, "package_id": package_id, "wave": "1", "code": sealed.codes[1]},
    )
    assert "error" not in opened.headers["location"]
    async with env.runtime.db.reader() as session:
        event = await session.scalar(select(t.Event).where(t.Event.kind == "wave_opened"))
    assert event.detail["proctor"] == PROCTOR_USER


async def test_signing_out_or_a_forged_token_ends_access(env) -> None:
    client = await proctor_client(env.runtime)
    page = await client.get("/")
    token = CSRF.search(page.text)[1]
    cookie = client.cookies.get(PROCTOR_COOKIE)
    out = await client.post("/logout", data={"csrf_token": token})
    assert out.headers["location"] == "/login"
    replay = _anonymous(env)  # the old cookie, kept by someone: its session is gone
    replay.cookies.set(PROCTOR_COOKIE, cookie, domain="master")
    assert (await replay.get("/")).status_code == 303

    forger = TokenSigner(b"x" * 32, f"momtahan-master:{LAB_ID}")  # not this master's secret
    fake = forger.issue("proctor", PROCTOR_USER, timedelta(hours=1))
    forged = _anonymous(env)
    forged.cookies.set(PROCTOR_COOKIE, fake, domain="master")
    assert (await forged.get("/")).status_code == 303


async def test_the_distributors_list_replaces_synced_accounts_but_never_local_ones(env) -> None:
    service = ProctorService(env.runtime)
    await service.add_local("it.lab", "Lab IT", "local-password-123")
    hashed = PasswordHasher().hash("synced-password-1")
    assert await service.replace_from_distributor(
        [SyncedProctor("amal", "Amal", hashed), SyncedProctor("omar", "Omar", hashed)]
    )
    assert not await service.replace_from_distributor(  # the same list again: nothing changes
        [SyncedProctor("amal", "Amal", hashed), SyncedProctor("omar", "Omar", hashed)]
    )
    omar = _anonymous(env)
    signed = await omar.post("/login", data={"username": "omar", "password": "synced-password-1"})
    assert signed.status_code == 303
    assert (await omar.get("/")).status_code == 200
    await service.replace_from_distributor([SyncedProctor("amal", "Amal", hashed)])  # omar removed
    assert (await omar.get("/")).status_code == 303  # his session ended with his account
    names = {p.username for p in await service.list()}
    assert names == {"amal", "it.lab"}  # the local emergency account stays


@pytest.mark.parametrize(
    "body",
    [
        {"format_version": 2, "lab_id": LAB_ID, "proctors": []},
        {"format_version": 1, "lab_id": "lab-other", "proctors": []},
        {"format_version": 1, "lab_id": LAB_ID, "proctors": [{"username": "BAD NAME"}]},
        {
            "format_version": 1,
            "lab_id": LAB_ID,
            "proctors": [{"username": "amal", "password_hash": "plain-text"}],
        },
    ],
)
def test_a_bad_proctor_list_changes_nothing(body) -> None:
    with pytest.raises(ValueError):
        parse_proctor_list(body, LAB_ID)


async def test_the_proctor_screen_shows_who_is_signed_in(env) -> None:
    await PackageImporter(env.runtime).import_package(make_package().data)
    page = await (await proctor_client(env.runtime)).get("/")
    assert "Test Proctor" in page.text and 'action="/logout"' in page.text


async def test_sign_in_explains_names_and_new_accounts(env) -> None:
    client = _anonymous(env)
    page = await client.get("/login")
    assert "not your name" in page.text and "every minute" in page.text
    named = await client.post("/login", data={"username": "Proctor of Lab 101", "password": "x"})
    assert named.status_code == 401 and "sign in with your username" in named.text
    unknown = await client.post("/login", data={"username": "new.one", "password": "x"})
    assert "within about a minute" in unknown.text
