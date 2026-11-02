"""Proctor accounts and sign-in on the proctor screen.

Accounts come from the distributor (the coordinator's People page): on each sync the master
replaces its list, so a removed proctor or a removed lab assignment ends their sign-in here too.
Lab IT can add a local emergency account (`lab-master-admin proctor add`) for a master whose link
isn't working yet; syncs never touch local accounts.

A sign-in is a session row plus a JWT cookie naming it (audience "proctor"). Every request checks
the token and that the session and its account still exist.
"""

import asyncio
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from exam_core.tokens import TokenError
from sqlalchemy import delete, func, select

from master.enums import EventKind, ProctorSource
from master.models import tables as t
from master.models.repositories import EventRepo
from master.runtime import Runtime
from master.signals import Signal, SignalError

AUDIENCE = "proctor"
USERNAME_RE = re.compile(r"^[a-z0-9._-]{2,63}$")
MIN_PASSWORD_LENGTH = 12
ADDRESS_MULTIPLIER = 4  # one proctor station may fail for a few usernames before it is blocked
_HASHER = PasswordHasher()
# compared against when the username is unknown, so a wrong username takes as long as a wrong
# password (made once, from a random value)
_DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(16))


@dataclass(frozen=True)
class ProctorSignedIn:
    username: str
    display_name: str
    session_id: str
    csrf_token: str


@dataclass(frozen=True)
class SyncedProctor:
    username: str
    display_name: str
    password_hash: str


def _verify(password_hash: str, password: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def parse_proctor_list(body: Any, lab_id: str) -> list[SyncedProctor]:
    """The distributor's answer, checked before anything is replaced."""
    if (
        not isinstance(body, dict)
        or body.get("format_version") != 1
        or body.get("lab_id") != lab_id
    ):
        raise ValueError("not a proctor list for this lab")
    out, seen = [], set()
    for item in body.get("proctors", []):
        username = str(item.get("username", ""))
        name = str(item.get("display_name", "")).strip()[:200]
        password_hash = str(item.get("password_hash", ""))
        if not USERNAME_RE.fullmatch(username) or not password_hash.startswith("$argon2"):
            raise ValueError(f"bad proctor entry {username!r}")
        if username in seen:
            raise ValueError(f"proctor {username!r} is listed twice")
        seen.add(username)
        out.append(SyncedProctor(username, name or username, password_hash))
    return out


class ProctorService:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime

    # ---- accounts -------------------------------------------------------------------------

    async def replace_from_distributor(self, proctors: list[SyncedProctor]) -> bool:
        """Make the distributor's accounts exactly `proctors` (local ones stay). Returns whether
        anything changed. Removed accounts' sessions end with them."""
        now = self.rt.clock.now()
        wanted = {p.username: p for p in proctors}
        changed = False
        async with self.rt.db.writer() as session, session.begin():
            rows = {r.username: r for r in (await session.scalars(select(t.Proctor))).all()}
            for username, row in rows.items():
                if row.source is ProctorSource.DISTRIBUTOR and username not in wanted:
                    await session.delete(row)
                    changed = True
            for username, p in wanted.items():
                row = rows.get(username)
                if row is not None and row.source is ProctorSource.LOCAL:
                    continue  # a local emergency account with the same name wins until removed
                if row is None:
                    session.add(
                        t.Proctor(
                            username=username,
                            display_name=p.display_name,
                            password_hash=p.password_hash,
                            source=ProctorSource.DISTRIBUTOR,
                            updated_at=now,
                        )
                    )
                    changed = True
                elif (row.display_name, row.password_hash) != (p.display_name, p.password_hash):
                    if row.password_hash != p.password_hash:  # a reset: sign them out here too
                        await session.execute(
                            delete(t.ProctorSession).where(t.ProctorSession.username == username)
                        )
                    row.display_name, row.password_hash, row.updated_at = (
                        p.display_name,
                        p.password_hash,
                        now,
                    )
                    changed = True
            if changed:
                await EventRepo(session).record(now, EventKind.PROCTORS_UPDATED, count=len(wanted))
        return changed

    async def add_local(self, username: str, display_name: str, password: str) -> None:
        username = username.strip().lower()
        if not USERNAME_RE.fullmatch(username):
            raise ValueError("usernames are 2-63 lower-case letters, digits, '.', '_' or '-'")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"the password needs at least {MIN_PASSWORD_LENGTH} characters")
        password_hash = await asyncio.to_thread(_HASHER.hash, password)
        now = self.rt.clock.now()
        async with self.rt.db.writer() as session, session.begin():
            row = await session.get(t.Proctor, username)
            if row is not None and row.source is ProctorSource.DISTRIBUTOR:
                raise ValueError(f"{username!r} comes from the distributor; choose another name")
            if row is None:
                session.add(
                    t.Proctor(
                        username=username,
                        display_name=display_name.strip() or username,
                        password_hash=password_hash,
                        source=ProctorSource.LOCAL,
                        updated_at=now,
                    )
                )
            else:
                row.display_name = display_name.strip() or username
                row.password_hash, row.updated_at = password_hash, now
            await EventRepo(session).record(now, EventKind.PROCTORS_UPDATED, local_added=username)

    async def remove_local(self, username: str) -> bool:
        async with self.rt.db.writer() as session, session.begin():
            row = await session.get(t.Proctor, username.strip().lower())
            if row is None or row.source is not ProctorSource.LOCAL:
                return False
            await session.delete(row)  # its sessions go with it (ON DELETE CASCADE)
            await EventRepo(session).record(
                self.rt.clock.now(), EventKind.PROCTORS_UPDATED, local_removed=row.username
            )
        return True

    async def list(self) -> list[t.Proctor]:
        async with self.rt.db.reader() as session:
            return list(
                (await session.scalars(select(t.Proctor).order_by(t.Proctor.username))).all()
            )

    # ---- sign-in --------------------------------------------------------------------------

    async def sign_in(self, username: str, password: str, address: str) -> tuple[str, str]:
        """Returns (JWT, CSRF token). Wrong username and wrong password look the same; too many
        failures for a username, or from one address, lock sign-in for the window."""
        username = username.strip().lower()[:64]
        now = self.rt.clock.now()
        settings = self.rt.settings
        since = now - timedelta(minutes=settings.PROCTOR_LOGIN_WINDOW_MINUTES)
        async with self.rt.db.reader() as session:
            by_user = await session.scalar(
                select(func.count())
                .select_from(t.ProctorLoginFailure)
                .where(
                    t.ProctorLoginFailure.username == username, t.ProctorLoginFailure.at >= since
                )
            )
            by_address = await session.scalar(
                select(func.count())
                .select_from(t.ProctorLoginFailure)
                .where(t.ProctorLoginFailure.address == address, t.ProctorLoginFailure.at >= since)
            )
            row = await session.get(t.Proctor, username)
        limit = settings.PROCTOR_LOGIN_MAX_FAILURES
        if (by_user or 0) >= limit or (by_address or 0) >= limit * ADDRESS_MULTIPLIER:
            raise SignalError(Signal.TOO_MANY_ATTEMPTS)
        stored = row.password_hash if row is not None else _DUMMY_HASH
        async with self.rt.password_checks:
            ok = await asyncio.to_thread(_verify, stored, password) and row is not None
        async with self.rt.db.writer() as session, session.begin():
            if not ok:
                session.add(t.ProctorLoginFailure(at=now, username=username, address=address))
                await session.execute(
                    delete(t.ProctorLoginFailure).where(t.ProctorLoginFailure.at < since)
                )
                await EventRepo(session).record(
                    now, EventKind.PROCTOR_SIGN_IN_FAILED, username=username, address=address
                )
            else:
                session_id, csrf = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
                expires = now + timedelta(hours=settings.PROCTOR_SESSION_HOURS)
                session.add(
                    t.ProctorSession(
                        id=session_id,
                        username=username,
                        csrf_token=csrf,
                        created_at=now,
                        expires_at=expires,
                    )
                )
                await session.execute(
                    delete(t.ProctorSession).where(t.ProctorSession.expires_at <= now)
                )
                await EventRepo(session).record(
                    now, EventKind.PROCTOR_SIGNED_IN, proctor=username, address=address
                )
        if not ok:
            raise SignalError(Signal.WRONG_CREDENTIALS)
        token = self.rt.tokens.issue(
            AUDIENCE,
            username,
            timedelta(hours=settings.PROCTOR_SESSION_HOURS),
            now=now,
            sid=session_id,
        )
        return token, csrf

    async def resolve(self, token: str | None) -> ProctorSignedIn | None:
        """The signed-in proctor, if the token is genuine and its session and account still
        exist. Checked against the master's own clock."""
        if not token:
            return None
        now = self.rt.clock.now()
        try:
            claims = self.rt.tokens.verify(token, AUDIENCE, now=now)
        except TokenError:
            return None
        async with self.rt.db.reader() as session:
            row = await session.get(t.ProctorSession, str(claims.get("sid", "")))
            proctor = await session.get(t.Proctor, claims["sub"]) if row else None
        if row is None or proctor is None or row.username != claims["sub"] or row.expires_at <= now:
            return None
        return ProctorSignedIn(proctor.username, proctor.display_name, row.id, row.csrf_token)

    async def sign_out(self, signed_in: ProctorSignedIn) -> None:
        async with self.rt.db.writer() as session, session.begin():
            await session.execute(
                delete(t.ProctorSession).where(t.ProctorSession.id == signed_in.session_id)
            )
            await EventRepo(session).record(
                self.rt.clock.now(), EventKind.PROCTOR_SIGNED_OUT, proctor=signed_in.username
            )
