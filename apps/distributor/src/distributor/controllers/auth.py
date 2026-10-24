"""Doctor and admin accounts: login with rate limiting, server-side sessions, logout."""

from dataclasses import dataclass
from datetime import datetime, timedelta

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
from distributor.settings import Settings
from distributor.signals import Signal, SignalError

IP_FAILURE_MULTIPLIER = 4  # an IP may fail for a few accounts before it is blocked


@dataclass(frozen=True)
class SignedIn:
    user: t.User
    csrf_token: str
    confirmed_at: datetime | None = None  # last password re-check in this session

    def confirmed_since(self, moment: datetime) -> bool:
        return self.confirmed_at is not None and self.confirmed_at >= moment


class AuthController:
    def __init__(self, session: AsyncSession, settings: Settings, passwords: Passwords) -> None:
        self.session = session
        self.settings = settings
        self.passwords = passwords

    async def login(self, username: str, password: str, ip: str, now: datetime) -> tuple[str, str]:
        """Return (session token, csrf token). Raises SignalError on failure."""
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
            if not ok or usable is None:
                await LoginFailureRepo(self.session).record(username, ip)
                await AuditRepo(self.session).record(username, AuditAction.LOGIN_FAILED, ip=ip)
                failed = True
            else:
                failed = False
                token, csrf = new_session_token(), new_csrf_token()
                expires = now + timedelta(minutes=self.settings.SESSION_TTL_MINUTES)
                await SessionRepo(self.session).create(usable.id, hash_token(token), csrf, expires)
                await SessionRepo(self.session).delete_expired(now)
                await AuditRepo(self.session).record(usable.username, AuditAction.LOGIN, ip=ip)
        if failed:  # raised after commit, so the failure is recorded
            raise SignalError(Signal.BAD_CREDENTIALS)
        return token, csrf

    async def resolve(self, token: str | None, now: datetime) -> SignedIn | None:
        if not token:
            return None
        found = await SessionRepo(self.session).active(hash_token(token), now)
        await end_read(self.session)
        if found is None:
            return None
        session_row, user = found
        return SignedIn(
            user=user, csrf_token=session_row.csrf_token, confirmed_at=session_row.confirmed_at
        )

    async def confirm_password(
        self, token: str, user: t.User, password: str, ip: str, now: datetime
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
                await SessionRepo(self.session).confirm(hash_token(token), now)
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
                    await SessionRepo(self.session).delete(hash_token(token))
        if locked:  # raised after commit, so the failure and the sign-out are kept
            raise SignalError(Signal.TOO_MANY_ATTEMPTS)
        if not ok:
            raise SignalError(Signal.BAD_CREDENTIALS)

    async def logout(self, token: str | None, username: str) -> None:
        if not token:
            return
        async with self.session.begin():
            await SessionRepo(self.session).delete(hash_token(token))
            await AuditRepo(self.session).record(username, AuditAction.LOGOUT)

    async def create_user(
        self, username: str, display_name: str, password: str, role: UserRole
    ) -> t.User:
        password_hash = await self.passwords.hash(password)
        async with self.session.begin():
            if await UserRepo(self.session).by_username(username):
                raise ValueError(f"user {username!r} already exists")
            return await UserRepo(self.session).create(username, display_name, password_hash, role)
