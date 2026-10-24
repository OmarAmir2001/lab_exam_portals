"""The master's clock and per-student timing: written test-first (brief §4 "Timer and answers")."""

from datetime import UTC, datetime, timedelta

import pytest
from exam_core.timer import MasterClock, SessionTiming, TimingState, compute_deadline

T0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
GRACE = timedelta(seconds=5)


class FakeClocks:
    def __init__(self, wall: datetime, mono: float = 1000.0) -> None:
        self.wall_value, self.mono_value = wall, mono

    def wall(self) -> datetime:
        return self.wall_value

    def mono(self) -> float:
        return self.mono_value

    def advance(self, seconds: float) -> None:
        self.wall_value += timedelta(seconds=seconds)
        self.mono_value += seconds


# ---- deadlines -------------------------------------------------------------------------------


def test_deadline_is_start_plus_duration_capped_by_cutoff() -> None:
    assert compute_deadline(T0, timedelta(minutes=15), None) == T0 + timedelta(minutes=15)
    cutoff = T0 + timedelta(minutes=10)
    assert compute_deadline(T0, timedelta(minutes=15), cutoff) == cutoff  # late student, capped
    with pytest.raises(ValueError):
        compute_deadline(T0, timedelta(0), None)


def test_states_running_grace_locked() -> None:
    timing = SessionTiming(started_at=T0, deadline=T0 + timedelta(minutes=15), grace=GRACE)
    assert timing.state(T0 + timedelta(minutes=5)) is TimingState.RUNNING
    assert timing.remaining(T0 + timedelta(minutes=5)) == timedelta(minutes=10)
    at_deadline = T0 + timedelta(minutes=15, seconds=3)
    assert timing.state(at_deadline) is TimingState.GRACE
    assert timing.accepts_writes(at_deadline)  # an answer already in flight is still saved
    assert timing.remaining(at_deadline) == timedelta(0)  # the portal shows 0
    after = T0 + timedelta(minutes=15, seconds=5, milliseconds=1)
    assert timing.state(after) is TimingState.LOCKED and not timing.accepts_writes(after)


# ---- the master clock ----------------------------------------------------------------------


def test_changing_the_system_clock_while_running_changes_nothing() -> None:
    fake = FakeClocks(T0)
    clock = MasterClock(wall=fake.wall, mono=fake.mono)
    fake.advance(60)
    assert clock.now() == T0 + timedelta(seconds=60)
    fake.wall_value -= timedelta(hours=1)  # someone sets the system clock back an hour
    fake.advance(30)
    assert clock.now() == T0 + timedelta(seconds=90)  # monotonic: still 90 s after start
    assert abs(clock.drift() + timedelta(hours=1)) < timedelta(seconds=1)  # and it is noticed


def test_restart_with_a_clock_set_back_gives_no_extra_time() -> None:
    floor = T0 + timedelta(minutes=10)  # the last moment the master recorded before the crash
    fake = FakeClocks(T0 + timedelta(minutes=2))  # system clock now earlier than that
    clock = MasterClock(wall=fake.wall, mono=fake.mono, floor=floor)
    assert clock.now() >= floor
    assert clock.started_behind_floor
    fake.advance(5)
    assert clock.now() == floor + timedelta(seconds=5)


def test_restart_with_a_sane_clock_uses_it() -> None:
    fake = FakeClocks(T0 + timedelta(minutes=12))
    clock = MasterClock(wall=fake.wall, mono=fake.mono, floor=T0 + timedelta(minutes=10))
    assert clock.now() == T0 + timedelta(minutes=12)
    assert not clock.started_behind_floor


def test_wall_clock_must_be_timezone_aware() -> None:
    with pytest.raises(ValueError):
        MasterClock(wall=lambda: datetime(2026, 1, 1), mono=lambda: 0.0)
