"""Keeping the master clock honest across restarts and logging clock jumps."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from exam_core.timer import MasterClock

from master.db import Database
from master.enums import EventKind
from master.models.repositories import CLOCK_FLOOR_KEY, EventRepo, MetaRepo

logger = logging.getLogger("master.clock")


async def load_floor(db: Database) -> datetime | None:
    async with db.reader() as session:
        value = await MetaRepo(session).get(CLOCK_FLOOR_KEY)
    return datetime.fromisoformat(value) if value else None


async def start_clock(
    db: Database, tick: timedelta, wall: Callable[[], datetime] | None = None
) -> MasterClock:
    """Never start earlier than the last recorded moment plus one heartbeat (the most time that
    can have passed unrecorded), so a clock set back before a restart gives no extra time.
    `wall` replaces the system clock (tests)."""
    floor = await load_floor(db)
    floor = floor + tick if floor else None
    clock = MasterClock(wall=wall, floor=floor) if wall else MasterClock(floor=floor)
    if clock.started_behind_floor:
        logger.warning("clock.behind_floor", extra={"floor": floor.isoformat() if floor else None})
        async with db.writer() as session, session.begin():
            await EventRepo(session).record(
                clock.now(), EventKind.CLOCK_BEHIND_FLOOR, floor=floor.isoformat() if floor else ""
            )
    return clock


class ClockKeeper:
    """Called every tick: persist the floor, and log when the system clock jumps."""

    def __init__(self, db: Database, clock: MasterClock, warn_after: timedelta) -> None:
        self.db = db
        self.clock = clock
        self.warn_after = warn_after
        self._last_drift = clock.drift()

    async def tick(self) -> None:
        now = self.clock.now()
        drift = self.clock.drift()
        jumped = abs(drift - self._last_drift) > self.warn_after
        async with self.db.writer() as session, session.begin():
            await MetaRepo(session).put(CLOCK_FLOOR_KEY, now.isoformat(timespec="microseconds"))
            if jumped:
                await EventRepo(session).record(
                    now,
                    EventKind.CLOCK_JUMP,
                    jump_seconds=round((drift - self._last_drift).total_seconds(), 3),
                )
        if jumped:
            logger.warning(
                "clock.jump", extra={"jump_s": (drift - self._last_drift).total_seconds()}
            )
        self._last_drift = drift
