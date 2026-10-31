"""Doctor and admin accounts: login with rate limiting, sessions, logout.

A sign-in is a server-side session (one row) and two cookies: a short-lived JWT naming the user and
the session (checked on every request, together with the session row, so ending a session works
at once), and a refresh token, stored only as a hash, that renews the JWT. The refresh token
rotates on every use; presenting an old one after the grace period ends the session, because only
a copy can do that.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from exam_core.tokens import TokenError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import AuditAction, UserRole
from distributor.models import tables as t
from distributor.models.repositories import (
    AuditRepo,
    LoginFailureRepo,
    SessionRepo,
    UserRepo,
    end_read,
)
from distributor.security import Passwords, hash_token, new_csrf_token, new_session_token
from distributor.settings import WEB_AUDIENCE, Settings
from distributor.signals import Signal, SignalError

IP_FAILURE_MULTIPLIER = 4  # an IP may fail for a few accounts before it is blocked


REFRESH_GRACE = timedelta(seconds=30)  # two requests renewing at once both succeed


@dataclass(frozen=True)
class Tokens:
    """Cookies to set: a new access JWT and, after a rotation, a new refresh token."""

    access: str
    refresh: str | None


@dataclass(frozen=True)
class SignedIn:
    user: t.User
    csrf_token: str
    session_id: uuid.UUID
    confirmed_at: datetime | None = None  # last password re-check in this session
    renewed: Tokens | None = None  # set when this request renewed the tokens

    def confirmed_since(self, moment: datetime) -> bool:
        return self.confirmed_at is not None and self.confirmed_at >= moment


class AuthController:
    def __init__(self, session: AsyncSession, settings: Settings, passwords: Passwords) -> None:
        self.session = session
        self.settings = settings
        self.passwords = passwords

    def _access(self, user: t.User, session_id: uuid.UUID, now: datetime) -> str:
        return self.settings.token_signer.issue(
            WEB_AUDIENCE,
            str(user.id),
            timedelta(minutes=self.settings.ACCESS_TOKEN_MINUTES),
            now=now,
            sid=str(session_id),
            role=user.role.value,
        )

    async def login(self, username: str, password: str, ip: str, now: datetime) -> Tokens:
        """The new sign-in's tokens. Raises SignalError on failure."""
        username = username.strip().lower()
        since = now - timedelta(minutes=self.settings.LOGIN_FAILURE_WINDOW_MINUTES)
        limit = self.settings.LOGIN_MAX_FAILURES
        async with self.session.begin():
            by_user, by_ip = await LoginFailureRepo(self.session).count_since(username, ip, since)
            if by_user >= limit or by_ip >= limit * IP_FAILURE_MULTIPLIER:
                raise SignalError(Signal.TOO_MANY_ATTEMPTS)
            user = await UserRepo(self.session).by_username(username)
            usable = user if user is not None and user.is_active else None
            ok = await self.passwords.verify(usable.password_hash if usable else None, password)
            failed = usable is None or not ok
            proctor = usable is not None and ok and usable.role is UserRole.PROCTOR
            if failed:
                await LoginFailureRepo(self.session).record(username, ip)
                await AuditRepo(self.session).record(username, AuditAction.LOGIN_FAILED, ip=ip)
            elif usable is not None and not proctor:
                refresh, csrf = new_session_token(), new_csrf_token()
                expires = now + timedelta(minutes=self.settings.SESSION_TTL_MINUTES)
                row = await SessionRepo(self.session).create(
                    usable.id, hash_token(refresh), csrf, expires
                )
                await SessionRepo(self.session).delete_expired(now)
                await AuditRepo(self.session).record(usable.username, AuditAction.LOGIN, ip=ip)
                tokens = Tokens(self._access(usable, row.id, now), refresh)
        if failed:  # raised after commit, so the failure is recorded
            raise SignalError(Signal.BAD_CREDENTIALS)
        if proctor:  # right password, wrong place: their screen is the lab's proctor screen
            raise SignalError(Signal.PROCTOR_ACCOUNT)
        return tokens

    async def resolve(
        self, access: str | None, refresh: str | None, now: datetime
    ) -> SignedIn | None:
        """Who is signed in: a valid access JWT naming a live session, else a refresh token
        (which renews both). None: sign in again."""
        if access:
            try:
                claims = self.settings.token_signer.verify(access, WEB_AUDIENCE)
                session_id = uuid.UUID(str(claims["sid"]))
            except (TokenError, ValueError):
                pass
            else:
                found = await SessionRepo(self.session).by_id(session_id, now)
                await end_read(self.session)
                if found is not None and str(found[1].id) == claims["sub"]:
                    row, user = found
                    return SignedIn(user, row.csrf_token, row.id, row.confirmed_at)
        if refresh:
            return await self._renew(refresh, now)
        return None

    async def _renew(self, refresh: str, now: datetime) -> SignedIn | None:
        sessions = SessionRepo(self.session)
        presented = hash_token(refresh)
        async with self.session.begin():
            found = await sessions.active(presented, now)
            if found is not None:
                row, user = found
                new_refresh = new_session_token()
                row.previous_token_hash, row.token_hash = row.token_hash, hash_token(new_refresh)
                row.rotated_at = now
                tokens = Tokens(self._access(user, row.id, now), new_refresh)
                return SignedIn(user, row.csrf_token, row.id, row.confirmed_at, tokens)
            stale = await sessions.by_previous_hash(presented)
            if stale is None:
                return None
            if stale.rotated_at is not None and now - stale.rotated_at <= REFRESH_GRACE:
                # another request renewed a moment ago: let this one through, keep its rotation
                live = await sessions.by_id(stale.id, now)
                if live is None:
                    return None
                row, user = live
                tokens = Tokens(self._access(user, row.id, now), None)
                return SignedIn(user, row.csrf_token, row.id, row.confirmed_at, tokens)
            # an old refresh token came back: only a copy can do that. End the session.
            await sessions.delete(stale.id)
            await AuditRepo(self.session).record(
                "system", AuditAction.REFRESH_TOKEN_REUSED, session=str(stale.id)
            )
        return None

    async def confirm_password(
        self, session_id: uuid.UUID, user: t.User, password: str, ip: str, now: datetime
    ) -> None:
        """Re-check the signed-in person's password before a sensitive action.

        The same failure counter and limits as sign-in, so a stolen session can't be used to
        guess the password: at the limit the session is ended and sign-in is locked out too.
        """
        since = now - timedelta(minutes=self.settings.LOGIN_FAILURE_WINDOW_MINUTES)
        limit = self.settings.LOGIN_MAX_FAILURES
        failures = LoginFailureRepo(self.session)
        async with self.session.begin():
            by_user, by_ip = await failures.count_since(user.username, ip, since)
            locked = by_user >= limit or by_ip >= limit * IP_FAILURE_MULTIPLIER
            ok = not locked and await self.passwords.verify(user.password_hash, password)
            if ok:
                await SessionRepo(self.session).confirm(session_id, now)
                await AuditRepo(self.session).record(
                    user.username, AuditAction.PASSWORD_CONFIRMED, ip=ip
                )
            else:
                if not locked:
                    await failures.record(user.username, ip)
                    await AuditRepo(self.session).record(
                        user.username, AuditAction.PASSWORD_CONFIRM_FAILED, ip=ip
                    )
                    locked = by_user + 1 >= limit
                if locked:
                    await SessionRepo(self.session).delete(session_id)
        if locked:  # raised after commit, so the failure and the sign-out are kept
            raise SignalError(Signal.TOO_MANY_ATTEMPTS)
        if not ok:
            raise SignalError(Signal.BAD_CREDENTIALS)

    async def logout(self, session_id: uuid.UUID, username: str) -> None:
        async with self.session.begin():
            await SessionRepo(self.session).delete(session_id)
            await AuditRepo(self.session).record(username, AuditAction.LOGOUT)

    async def create_user(
        self, username: str, display_name: str, password: str, role: UserRole
    ) -> t.User:
        password_hash = await self.passwords.hash(password)
        async with self.session.begin():
            if await UserRepo(self.session).by_username(username):
                raise ValueError(f"user {username!r} already exists")
            return await UserRepo(self.session).create(username, display_name, password_hash, role)
