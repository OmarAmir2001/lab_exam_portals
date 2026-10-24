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
    cookie = response.headers["set-cookie"].lower()
    assert response.status_code == 303
    assert "httponly" in cookie and "samesite=lax" in cookie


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
