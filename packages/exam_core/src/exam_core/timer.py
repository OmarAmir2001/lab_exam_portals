"""Exam timing. The lab master is the only clock that matters (brief §4).

`MasterClock` reads the wall clock once, at start, and then advances by the monotonic clock,
so changing the system clock while an exam runs changes nothing. After a restart it never
starts earlier than the last moment the master recorded (`floor`), so setting the clock back
and restarting cannot give anyone extra time. `drift()` exposes the gap between the system
clock and ours, so jumps can be logged.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum


class TimingState(StrEnum):
    RUNNING = "running"
    GRACE = "grace"  # past the deadline, still saving answers already in flight
    LOCKED = "locked"


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MasterClock:
    def __init__(
        self,
        *,
        wall: Callable[[], datetime] = _utc_now,
        mono: Callable[[], float] = time.monotonic,
        floor: datetime | None = None,
    ) -> None:
        start = wall()
        if start.tzinfo is None:
            raise ValueError("the wall clock must return timezone-aware datetimes")
        self._wall = wall
        self._mono = mono
        self.started_behind_floor = floor is not None and start < floor
        self._base_wall = floor if self.started_behind_floor and floor is not None else start
        self._base_mono = mono()

    def now(self) -> datetime:
        return self._base_wall + timedelta(seconds=self._mono() - self._base_mono)

    def drift(self) -> timedelta:
        """System wall clock minus the master clock (negative: the system clock went back)."""
        return self._wall() - self.now()


def compute_deadline(
    started_at: datetime, duration: timedelta, wave_cutoff: datetime | None
) -> datetime:
    """Each student's own deadline: start + duration, but never past the wave cutoff."""
    if duration <= timedelta(0):
        raise ValueError("the exam duration must be positive")
    deadline = started_at + duration
    return min(deadline, wave_cutoff) if wave_cutoff is not None else deadline


@dataclass(frozen=True)
class SessionTiming:
    started_at: datetime
    deadline: datetime
    grace: timedelta

    def state(self, now: datetime) -> TimingState:
        if now <= self.deadline:
            return TimingState.RUNNING
        if now <= self.deadline + self.grace:
            return TimingState.GRACE
        return TimingState.LOCKED

    def accepts_writes(self, now: datetime) -> bool:
        return self.state(now) is not TimingState.LOCKED

    def remaining(self, now: datetime) -> timedelta:
        """What the portal displays: never negative."""
        return max(self.deadline - now, timedelta(0))
