"""Which device may act for the student at a seat: the one holding their session token.

A seat is a PC known by its address, but an address alone is weak on a shared network. So once a
student is checked in, their exam session is bound to one browser by a JWT (audience "student")
naming the session, its seat and a version number; every call that reads or changes the exam
must carry it.

- Signing in at the PC binds the session there (signing in again re-binds it, e.g. after the
  browser lost its data).
- A student checked in by the proctor is bound by the first request from that seat's PC.
- Moving the student to another seat (or "reconnecting" to the same one) bumps the version: the
  old browser's token stops working and the next request from the seat binds again.
"""

from datetime import timedelta

from exam_core.tokens import TokenError

from master.enums import ACTIVE_SESSION_STATES
from master.models import tables as t
from master.models.repositories import SessionRepo
from master.runtime import Runtime

AUDIENCE = "student"
COOKIE = "momtahan_student"
COOKIE_PATH = "/api/portal"


class SeatAccess:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime

    def _issue(self, row: t.ExamSession) -> str:
        return self.rt.tokens.issue(
            AUDIENCE,
            row.student_id,
            timedelta(hours=self.rt.settings.STUDENT_TOKEN_HOURS),
            now=self.rt.clock.now(),
            sid=row.id,
            seat=row.seat,
            ver=row.token_version,
        )

    def _valid(self, token: str | None, row: t.ExamSession) -> bool:
        if not token:
            return False
        try:
            claims = self.rt.tokens.verify(token, AUDIENCE, now=self.rt.clock.now())
        except TokenError:
            return False
        return (
            claims.get("sid") == row.id
            and claims.get("seat") == row.seat
            and claims.get("ver") == row.token_version
            and claims["sub"] == row.student_id
        )

    async def check(self, seat: int, token: str | None) -> tuple[bool, str | None]:
        """(allowed, a new token to give this browser). Not allowed: the session is bound to
        another browser, or this one's token is no longer current."""
        async with self.rt.db.reader() as session:
            row = await SessionRepo(session).latest_at_seat(seat)
        if row is None or row.state not in ACTIVE_SESSION_STATES:
            return True, None  # nothing to protect here; the exam calls refuse on their own
        if row.token_bound:
            return self._valid(token, row), None
        async with self.rt.db.writer() as session, session.begin():
            fresh = await session.get(t.ExamSession, row.id)
            if fresh is None or fresh.seat != seat:
                return False, None
            if fresh.token_bound:  # another request bound it a moment ago
                return self._valid(token, fresh), None
            fresh.token_bound = True
            return True, self._issue(fresh)

    async def bind_after_sign_in(self, seat: int) -> str | None:
        """The student proved who they are at this PC: bind (or re-bind) their session here."""
        async with self.rt.db.writer() as session, session.begin():
            row = await SessionRepo(session).active_at_seat(seat)
            if row is None:
                return None
            if row.token_bound:
                row.token_version += 1  # any other browser's token stops working
            row.token_bound = True
            return self._issue(row)
