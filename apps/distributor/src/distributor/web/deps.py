"""Shared dependencies: settings, DB session, the signed-in user, CSRF, owned subjects."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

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
    token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    signed_in = await AuthController(session, settings, passwords).resolve(token, datetime.now(UTC))
    if signed_in is None:
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(quote(path, safe="/?=&"))
    request.state.csrf_token = signed_in.csrf_token
    return signed_in


class PasswordConfirmRequired(Exception):
    """A sensitive action needs the password re-entered; `back` is where to return afterwards."""

    def __init__(self, back: str) -> None:
        super().__init__(back)
        self.back = back


def referer_path(request: Request, default: str) -> str:
    """The page a form was posted from, if it is on this site; otherwise `default`."""
    referer = urlsplit(request.headers.get("referer", ""))
    if referer.netloc != request.headers.get("host"):
        return default
    path = referer.path + (f"?{referer.query}" if referer.query else "")
    return safe_path(path, default)


def ensure_recent_password(
    request: Request, signed_in: SignedIn, settings: Settings, default_back: str
) -> None:
    """Sensitive actions: the person re-entered their password in the last few minutes."""
    window = datetime.now(UTC) - timedelta(minutes=settings.PASSWORD_CONFIRM_MINUTES)
    if not signed_in.confirmed_since(window):
        raise PasswordConfirmRequired(referer_path(request, default_back))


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
