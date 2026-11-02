"""Shared dependencies: settings, DB session, the signed-in user, CSRF, owned subjects."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.auth import AuthController, SignedIn
from distributor.models import tables as t
from distributor.models.repositories import SubjectRepo, end_read
from distributor.security import Passwords, tokens_match
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web.templating import safe_path

CSRF_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"


class LoginRequired(Exception):
    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_passwords(request: Request) -> Passwords:
    return request.app.state.passwords


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.sessionmaker() as session:
        yield session


async def current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    passwords: Passwords = Depends(get_passwords),
) -> SignedIn:
    signed_in = await AuthController(session, settings, passwords).resolve(
        request.cookies.get(settings.SESSION_COOKIE_NAME),
        request.cookies.get(settings.REFRESH_COOKIE_NAME),
        datetime.now(UTC),
    )
    if signed_in is None:
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(quote(path, safe="/?=&"))
    request.state.csrf_token = signed_in.csrf_token
    if signed_in.renewed is not None:  # written onto the response by RenewedTokens
        request.state.renewed_tokens = signed_in.renewed
    return signed_in


class PasswordConfirmRequired(Exception):
    """A sensitive action needs the password re-entered; `back` is where to return afterwards."""

    def __init__(self, back: str) -> None:
        super().__init__(back)
        self.back = back


def page_for_action(path: str, default: str) -> str:
    """The page a sensitive action belongs to, for returning after the password check.

    Always a page that can be opened: not the page the form was on, which may be another
    action's result (after "Build packages" the address is .../build, which only accepts a form
    and would answer "Method Not Allowed"). Derived from our own route, never from the browser.
    """
    parts = path.strip("/").split("/")
    if parts[:2] == ["admin", "exams"] and len(parts) >= 3:
        back = f"/admin/exams/{parts[2]}"
    elif parts[0] == "admin" and len(parts) >= 2:
        back = f"/admin/{parts[1]}"  # labs, users, subjects, settings
    elif parts[0] == "subjects" and len(parts) >= 5 and parts[2] == "questions":
        back = f"/subjects/{parts[1]}/questions" + ("/retired" if parts[-1] == "restore" else "")
    else:
        back = default
    return safe_path(back, default)


def ensure_recent_password(
    request: Request, signed_in: SignedIn, settings: Settings, default_back: str
) -> None:
    """Sensitive actions: the person re-entered their password in the last few minutes."""
    window = datetime.now(UTC) - timedelta(minutes=settings.PASSWORD_CONFIRM_MINUTES)
    if not signed_in.confirmed_since(window):
        raise PasswordConfirmRequired(page_for_action(request.url.path, default_back))


async def require_csrf(request: Request, signed_in: SignedIn = Depends(current_user)) -> SignedIn:
    given = request.headers.get(CSRF_HEADER)
    if given is None:
        form = await request.form()
        value = form.get(CSRF_FIELD)
        given = value if isinstance(value, str) else None
    if not tokens_match(signed_in.csrf_token, given):
        raise SignalError(Signal.CSRF_FAILED)
    return signed_in


async def owned_subject(
    code: str,
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> t.Subject:
    """The path names a subject; only ownership decides access. 404 either way, so codes can't
    be probed."""
    subject = await SubjectRepo(session).owned_by(code, signed_in.user.id)
    await end_read(session)
    if subject is None:
        raise SignalError(Signal.NOT_FOUND)
    return subject


async def owned_subject_confirmed(
    request: Request,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
) -> t.Subject:
    """A doctor's sensitive action on their own subject: ownership first (others get 404, never
    a password prompt), then a recent password re-check."""
    ensure_recent_password(request, signed_in, settings, f"/subjects/{subject.code}/questions")
    return subject
