from distributor.web.app import create_web_app

from tests.distributor.conftest import make_client
from tests.distributor.helpers import PASSWORD, add_doctor, signed_in


async def _client(db, settings, addr=("127.0.0.1", 50000)):
    app = create_web_app(settings)
    app.state.db = db
    return await make_client(app, addr)


async def test_sign_in_sets_a_hardened_cookie_and_lists_own_subjects(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    await add_doctor(db, settings, "dr.omar", "IS201")
    doctor = await signed_in(db, settings, "dr.amal")
    page = await doctor.client.get("/subjects")
    assert "CS101" in page.text and "IS201" not in page.text

    client = await _client(db, settings)
    response = await client.post("/login", data={"username": "DR.AMAL", "password": PASSWORD})
    assert response.status_code == 303
    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2  # the access JWT and the refresh token
    for cookie in cookies:
        assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    access = next(c for c in cookies if c.startswith(settings.SESSION_COOKIE_NAME + "="))
    token = access.split(";")[0].split("=", 1)[1]
    claims = settings.token_signer.verify(token, "distributor-web")
    assert claims["role"] == "doctor" and claims["sid"] and claims["exp"] - claims["iat"] == 15 * 60


async def test_access_tokens_renew_rotate_and_a_stolen_refresh_token_ends_the_session(
    db, settings
) -> None:
    from datetime import UTC, datetime, timedelta

    from distributor.controllers.auth import REFRESH_GRACE, AuthController
    from distributor.security import Passwords

    await add_doctor(db, settings, "dr.amal", "CS101")
    now = datetime.now(UTC)
    async with db.sessionmaker() as session:
        auth = AuthController(session, settings, Passwords(settings))
        tokens = await auth.login("dr.amal", PASSWORD, "127.0.0.1", now)
    async with db.sessionmaker() as session:  # the access token alone is enough while valid
        auth = AuthController(session, settings, Passwords(settings))
        me = await auth.resolve(tokens.access, None, now)
        assert me is not None and me.renewed is None
        forged = tokens.access[:-3] + ("AAA" if not tokens.access.endswith("AAA") else "BBB")
        assert await auth.resolve(forged, None, now) is None  # a changed token is refused
    async with db.sessionmaker() as session:  # no access token: the refresh token renews both
        renewed = await AuthController(session, settings, Passwords(settings)).resolve(
            None, tokens.refresh, now
        )
    assert renewed is not None and renewed.renewed.refresh not in (None, tokens.refresh)
    async with db.sessionmaker() as session:  # a parallel request with the old one: let through
        twin = await AuthController(session, settings, Passwords(settings)).resolve(
            None, tokens.refresh, now + timedelta(seconds=5)
        )
    assert twin is not None and twin.renewed.refresh is None
    later = now + REFRESH_GRACE + timedelta(seconds=1)
    async with db.sessionmaker() as session:  # the old one again, later: only a copy does that
        stolen = await AuthController(session, settings, Passwords(settings)).resolve(
            None, tokens.refresh, later
        )
    assert stolen is None
    async with db.sessionmaker() as session:  # the whole session ended, even the new tokens
        auth = AuthController(session, settings, Passwords(settings))
        assert await auth.resolve(renewed.renewed.access, None, later) is None
        assert await auth.resolve(None, renewed.renewed.refresh, later) is None


async def test_removing_access_ends_a_valid_access_token_at_once(db, settings) -> None:
    from distributor.models import tables as t
    from sqlalchemy import update

    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    assert (await doctor.client.get("/subjects")).status_code == 200
    async with db.sessionmaker() as session, session.begin():
        await session.execute(update(t.User).values(is_active=False))
    after = await doctor.client.get("/subjects")
    assert after.status_code == 303 and after.headers["location"].startswith("/login")


async def test_wrong_password_then_lockout(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    client = await _client(db, settings)
    for _ in range(settings.LOGIN_MAX_FAILURES):
        bad = await client.post(
            "/login", data={"username": "dr.amal", "password": "nope-nope-nope"}
        )
        assert bad.status_code == 401 and "Wrong username or password" in bad.text
    locked = await client.post("/login", data={"username": "dr.amal", "password": PASSWORD})
    assert locked.status_code == 429
    unknown = await client.post("/login", data={"username": "nobody", "password": "x" * 12})
    assert unknown.status_code == 401  # same answer for unknown users


async def test_pages_need_sign_in_and_next_is_safe(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    client = await _client(db, settings)
    response = await client.get("/subjects/CS101")
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/subjects/CS101"

    evil = await client.post(
        "/login", data={"username": "dr.amal", "password": PASSWORD, "next": "//evil.example/x"}
    )
    assert evil.headers["location"] == "/subjects"


async def test_writes_need_csrf_and_same_origin(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    assert (await doctor.client.post("/logout")).status_code == 403
    cross = await doctor.client.post(
        "/logout", data={"csrf_token": doctor.csrf}, headers={"origin": "http://evil.example"}
    )
    assert cross.status_code == 403
    ok = await doctor.client.post("/logout", data={"csrf_token": doctor.csrf})
    assert ok.status_code == 303
    assert (await doctor.client.get("/subjects")).status_code == 303  # session gone


async def test_network_allowlist_and_security_headers(db, settings) -> None:
    outside = await _client(db, settings, ("203.0.113.9", 4000))
    assert (await outside.get("/login")).status_code == 403
    inside = await _client(db, settings)
    response = await inside.get("/login")
    assert response.status_code == 200
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-request-id"]


async def test_health_and_ready(db, settings) -> None:
    client = await _client(db, settings)
    assert (await client.get("/api/v1/health")).json() == {"signal": "ok"}
    assert (await client.get("/api/v1/ready")).json() == {"signal": "ok"}


async def test_an_expired_access_cookie_is_renewed_on_the_next_page(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    doctor.client.cookies.delete(settings.SESSION_COOKIE_NAME)  # as when it expires
    page = await doctor.client.get("/subjects")
    assert page.status_code == 200
    names = {c.split("=", 1)[0] for c in page.headers.get_list("set-cookie")}
    assert names == {settings.SESSION_COOKIE_NAME, settings.REFRESH_COOKIE_NAME}
    assert (await doctor.client.get("/subjects")).status_code == 200  # the new pair works
