"""Password re-check before the coordinator's sensitive actions ("confirm your password")."""

from datetime import UTC, datetime, timedelta

import pytest
from distributor.enums import AuditAction
from distributor.models import tables as t
from sqlalchemy import select, update

from tests.distributor.helpers import PASSWORD, add_doctor, signed_in
from tests.distributor.test_web_admin import _admin

# Every guarded action: (path, form, the page it returns to after the password check). The routes
# refuse before reading the form, so placeholder IDs are enough.
NOBODY = "00000000-0000-0000-0000-000000000000"
GUARDED = [
    ("/admin/exams/cs101-mid/wave-codes", {}, "/admin/exams/cs101-mid"),
    ("/admin/exams/cs101-mid/passwords", {}, "/admin/exams/cs101-mid"),
    ("/admin/exams/cs101-mid/publish", {}, "/admin/exams/cs101-mid"),
    ("/admin/labs/lab-a/enroll", {}, "/admin/labs"),
    ("/admin/labs/lab-a/revoke", {}, "/admin/labs"),
    ("/admin/labs/lab-a/remove", {}, "/admin/labs"),
    ("/admin/labs/lab-a/restore", {}, "/admin/labs"),
    (f"/admin/users/{NOBODY}/password", {"password": "x" * 16}, "/admin/users"),
    (f"/admin/users/{NOBODY}/active", {"active": "false"}, "/admin/users"),
    ("/admin/subjects/CS101/owners", {"username": "dr.amal", "owner": "true"}, "/admin/subjects"),
]


async def _coordinator(db, settings):
    return await _admin(db, settings, confirmed=False)


async def _user_id(db, username: str):
    async with db.sessionmaker() as session:
        return await session.scalar(select(t.User.id).where(t.User.username == username))


@pytest.mark.parametrize(("path", "form", "back"), GUARDED)
async def test_each_sensitive_action_asks_for_the_password_first(
    db, settings, path, form, back
) -> None:
    admin = await _coordinator(db, settings)
    response = await admin.client.post(
        path,
        data={"csrf_token": admin.csrf, **form},
        # the page the form was on doesn't matter: it may be another action's result
        headers={"referer": "http://testserver/admin/exams/cs101-mid/build"},
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/confirm-password?next={back}"


async def test_confirm_then_act_then_the_window_expires(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    admin = await _coordinator(db, settings)
    doctor_id = await _user_id(db, "dr.amal")
    reset = f"/admin/users/{doctor_id}/password"
    form = {"csrf_token": admin.csrf, "password": "a brand new password"}

    asked = await admin.client.post(
        reset, data=form, headers={"referer": "http://testserver/admin/users"}
    )
    assert asked.headers["location"] == "/confirm-password?next=/admin/users"
    page = await admin.client.get("/confirm-password?next=/admin/users")
    assert page.status_code == 200 and "Confirm your password" in page.text

    wrong = await admin.client.post(
        "/confirm-password",
        data={"csrf_token": admin.csrf, "password": "not it", "next": "/admin/users"},
    )
    assert wrong.status_code == 400 and "password is wrong" in wrong.text
    right = await admin.client.post(
        "/confirm-password",
        data={"csrf_token": admin.csrf, "password": PASSWORD, "next": "/admin/users"},
    )
    assert right.status_code == 303
    assert right.headers["location"] == "/admin/users?done=password_confirmed"

    done = await admin.client.post(reset, data=form)
    assert done.status_code == 303 and "done=password_reset" in done.headers["location"]

    async with db.sessionmaker() as session, session.begin():
        await session.execute(
            update(t.Session).values(confirmed_at=datetime.now(UTC) - timedelta(minutes=10))
        )
    again = await admin.client.post(
        reset, data=form, headers={"referer": "http://testserver/admin/users"}
    )
    assert again.headers["location"].startswith("/confirm-password")

    async with db.sessionmaker() as session:
        actions = list(
            await session.scalars(
                select(t.AuditEntry.action).where(t.AuditEntry.actor == "coordinator")
            )
        )
    assert AuditAction.PASSWORD_CONFIRMED in actions
    assert AuditAction.PASSWORD_CONFIRM_FAILED in actions


async def test_too_many_wrong_passwords_end_the_session(db, settings) -> None:
    admin = await _coordinator(db, settings)
    for _ in range(settings.LOGIN_MAX_FAILURES):
        await admin.client.post(
            "/confirm-password",
            data={"csrf_token": admin.csrf, "password": "guess", "next": "/admin"},
        )
    gone = await admin.client.get("/admin")
    assert gone.status_code == 303 and gone.headers["location"].startswith("/login")
    # and the same lockout as sign-in applies: the right password doesn't get back in yet
    login = await admin.client.post(
        "/login", data={"username": "coordinator", "password": PASSWORD}
    )
    assert login.status_code != 303


async def test_doctors_get_not_found_not_a_password_prompt(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    response = await doctor.client.post(
        "/admin/exams/cs101-mid/wave-codes", data={"csrf_token": doctor.csrf}
    )
    assert response.status_code == 404


async def test_the_return_address_stays_on_this_site(db, settings) -> None:
    admin = await _coordinator(db, settings)
    for bad in ("//evil.example/x", "https://evil.example/", "/\\evil"):
        page = await admin.client.post(
            "/confirm-password", data={"csrf_token": admin.csrf, "password": PASSWORD, "next": bad}
        )
        assert page.headers["location"] == "/admin?done=password_confirmed", bad


async def test_the_return_address_comes_from_our_route_not_the_browser(db, settings) -> None:
    admin = await _coordinator(db, settings)
    asked = await admin.client.post(
        "/admin/exams/x/publish",
        data={"csrf_token": admin.csrf},
        headers={"referer": "https://evil.example/admin/labs"},
    )
    assert asked.headers["location"] == "/confirm-password?next=/admin/exams/x"


async def test_publishing_right_after_a_build_returns_to_a_page_that_opens(db, settings) -> None:
    """Owner report: "Method Not Allowed". After "Build packages" the address bar shows
    .../build (a form-only address); the password check used to send the browser back there."""
    from tests.distributor.test_lifecycle import _built

    await _built(db, settings)
    admin = await _coordinator(db, settings)
    built = await admin.client.post("/admin/exams/cs101-mid/build", data={"csrf_token": admin.csrf})
    assert str(built.url).endswith("/admin/exams/cs101-mid/build")  # the page stays at .../build
    assert (await admin.client.get(str(built.url))).status_code == 405  # which can't be opened
    asked = await admin.client.post(
        "/admin/exams/cs101-mid/publish",
        data={"csrf_token": admin.csrf},
        headers={"referer": "http://testserver/admin/exams/cs101-mid/build"},
    )
    page = await admin.client.get(asked.headers["location"])
    assert page.status_code == 200
    confirmed = await admin.client.post(
        "/confirm-password",
        data={"csrf_token": admin.csrf, "password": PASSWORD, "next": "/admin/exams/cs101-mid"},
    )
    back = await admin.client.get(confirmed.headers["location"])
    assert back.status_code == 200 and "Password confirmed" in back.text
    published = await admin.client.post(
        "/admin/exams/cs101-mid/publish", data={"csrf_token": admin.csrf}
    )
    assert published.headers["location"] == "/admin/exams/cs101-mid?done=published"


async def test_ordinary_actions_do_not_ask(db, settings) -> None:
    admin = await _coordinator(db, settings)
    created = await admin.client.post(
        "/admin/users",
        data={
            "csrf_token": admin.csrf,
            "username": "dr.new",
            "display_name": "Dr New",
            "role": "doctor",
            "password": "a first password",
        },
    )
    assert created.status_code == 303 and "done=user_created" in created.headers["location"]
