"""Shared dependencies: settings, DB session, the signed-in user, CSRF, owned subjects."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.auth import AuthController, SignedIn
from distributor.models import tables as t
from distributor.models.repositories import SubjectRepo, end_read
from distributor.security import Passwords, tokens_match
from distributor.settings import Settings
from distributor.signals import Signal, SignalError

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
