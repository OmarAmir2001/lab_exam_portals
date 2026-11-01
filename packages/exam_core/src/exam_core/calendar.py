"""The week calendar both proctor and coordinator screens draw (a Google-Calendar-style week).

Pure layout, no web code: each item becomes a block in its day's column, in 15-minute rows
from the first to the last hour shown, and items that overlap share the column side by side
(lanes). The pages turn rows and lanes into CSS grid classes (no inline styles: the CSP
forbids them), so rows and lanes are capped at what the stylesheet provides.
"""

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo

SLOT_MINUTES = 15
SLOTS_PER_HOUR = 60 // SLOT_MINUTES
DAY_HOURS = (8, 18)  # always shown; widened to fit earlier or later waves
MAX_LANES = 6  # side-by-side blocks in one day
GRID_COLUMNS = 12  # a day column is 12 grid columns: 1, 2, 3, 4 or 6 lanes share it evenly
SATURDAY = 5  # date.weekday(): the institute's week starts on Saturday
DASH = "\u2013"  # en dash between times and dates


@dataclass(frozen=True)
class CalendarItem:
    key: str
    start: datetime  # timezone-aware
    end: datetime
    title: str
    detail: str  # one short line under the title (lab, wave)
    href: str
    tone: int  # colour index; the page maps it to a palette class
    state: str  # shown as a word and styles the block (e.g. "open", "sealed", "draft")
    timed: bool = True  # False: no set time; listed for its day, not placed on the grid


@dataclass(frozen=True)
class PlacedItem:
    item: CalendarItem
    row: int  # 1-based 15-minute row from first_hour
    span: int
    lane: int  # 0-based
    lanes: int
    time_label: str
    starts_before: bool = False  # cut at the day's start (began the day before)
    ends_after: bool = False  # cut at midnight

    @property
    def start_label(self) -> str:
        return self.time_label.split(DASH)[0]

    @property
    def short(self) -> bool:
        """Under 45 minutes tall: one line (start and title) instead of three."""
        return self.span < 3

    @property
    def col_span(self) -> int:
        lanes = 6 if self.lanes == 5 else self.lanes  # 12 doesn't split in five
        return GRID_COLUMNS // lanes

    @property
    def col_start(self) -> int:
        return self.lane * self.col_span + 1


@dataclass
class CalendarDay:
    date: date
    is_today: bool
    items: list[PlacedItem] = field(default_factory=list)
    untimed: list[CalendarItem] = field(default_factory=list)
    now_row: int | None = None


@dataclass(frozen=True)
class CalendarWeek:
    start: date
    days: list[CalendarDay]
    first_hour: int
    last_hour: int  # exclusive
    previous: date
    next: date

    @property
    def rows(self) -> int:
        return (self.last_hour - self.first_hour) * SLOTS_PER_HOUR

    @property
    def hours(self) -> list[tuple[int, int]]:
        """(hour, its first row) for the labels down the side."""
        return [
            (h, (h - self.first_hour) * SLOTS_PER_HOUR + 1)
            for h in range(self.first_hour, self.last_hour)
        ]

    @property
    def title(self) -> str:
        end = self.start + timedelta(days=6)
        if self.start.month == end.month:
            return f"{self.start.day}{DASH}{end.day} {end:%B %Y}"
        if self.start.year == end.year:
            return f"{self.start.day} {self.start:%b} {DASH} {end.day} {end:%b %Y}"
        return f"{self.start.day} {self.start:%b %Y} {DASH} {end.day} {end:%b %Y}"


def week_start(day: date, first_weekday: int = SATURDAY) -> date:
    return day - timedelta(days=(day.weekday() - first_weekday) % 7)


def _minutes(moment: datetime, day: date, zone: tzinfo) -> float:
    """Minutes from the day's local midnight (clipped to the day)."""
    midnight = datetime.combine(day, time(), zone)
    return min(max((moment - midnight).total_seconds() / 60, 0), 24 * 60)


def _lanes(spans: list[tuple[float, float, int]]) -> dict[int, tuple[int, int]]:
    """index -> (lane, lanes in its overlapping group). spans: (start, end, index) sorted."""
    out: dict[int, tuple[int, int]] = {}
    group: list[tuple[int, int]] = []  # (index, lane)
    lane_ends: list[float] = []
    group_end = -1.0

    def close() -> None:
        for index, lane in group:
            out[index] = (lane, min(len(lane_ends), MAX_LANES))

    for start, end, index in spans:
        if group and start >= group_end:
            close()
            group, lane_ends = [], []
        lane = next((n for n, e in enumerate(lane_ends) if e <= start), len(lane_ends))
        if lane == len(lane_ends):
            lane_ends.append(end)
        else:
            lane_ends[lane] = end
        group.append((index, min(lane, MAX_LANES - 1)))
        group_end = max(group_end, end)
    if group:
        close()
    return out


def build_week(
    items: list[CalendarItem],
    *,
    anchor: date,
    zone: tzinfo,
    now: datetime,
    first_weekday: int = SATURDAY,
) -> CalendarWeek:
    start = week_start(anchor, first_weekday)
    today = now.astimezone(zone).date()
    days = [
        CalendarDay(start + timedelta(days=n), start + timedelta(days=n) == today) for n in range(7)
    ]
    first, last = DAY_HOURS
    pieces: list[tuple[int, CalendarItem, float, float]] = []  # (day index, item, from, to)
    for item in items:
        local_start, local_end = item.start.astimezone(zone), item.end.astimezone(zone)
        for n, day in enumerate(days):
            if not item.timed:
                if local_start.date() == day.date:
                    day.untimed.append(item)
                continue
            begin, finish = (
                _minutes(local_start, day.date, zone),
                _minutes(local_end, day.date, zone),
            )
            if finish <= begin or local_end <= datetime.combine(day.date, time(), zone):
                continue
            if local_start >= datetime.combine(day.date + timedelta(days=1), time(), zone):
                continue
            pieces.append((n, item, begin, finish))
            first = min(first, int(begin // 60))
            last = max(last, math.ceil(finish / 60))
    for n, day in enumerate(days):
        mine = sorted(((b, f, i) for i, (d, _, b, f) in enumerate(pieces) if d == n))
        lanes = _lanes(mine)
        for begin, finish, index in mine:
            _, item, _, _ = pieces[index]
            lane, count = lanes[index]
            row = int((begin - first * 60) // SLOT_MINUTES) + 1
            span = max(1, math.ceil((finish - begin) / SLOT_MINUTES))
            local_start, local_end = item.start.astimezone(zone), item.end.astimezone(zone)
            day.items.append(
                PlacedItem(
                    item=item,
                    row=row,
                    span=span,
                    lane=lane,
                    lanes=count,
                    time_label=f"{local_start:%H:%M}{DASH}{local_end:%H:%M}",
                    starts_before=local_start.date() < day.date,
                    ends_after=local_end.date() > day.date and local_end.time() != time(),
                )
            )
        if day.is_today:
            minutes = _minutes(now.astimezone(zone), day.date, zone)
            if first * 60 <= minutes < last * 60:
                day.now_row = int((minutes - first * 60) // SLOT_MINUTES) + 1
    return CalendarWeek(
        start=start,
        days=days,
        first_hour=first,
        last_hour=last,
        previous=start - timedelta(days=7),
        next=start + timedelta(days=7),
    )
