"""The week calendar's layout: days, 15-minute rows, and side-by-side lanes for overlaps."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from exam_core.calendar import CalendarItem, build_week, week_start

CAIRO = ZoneInfo("Africa/Cairo")
NOW = datetime(2026, 11, 4, 10, 7, tzinfo=CAIRO)  # a Wednesday


def _item(key: str, day: int, hour: int, minutes: int, length: int = 60, **kw) -> CalendarItem:
    start = datetime(2026, 11, day, hour, minutes, tzinfo=CAIRO)
    return CalendarItem(
        key=key,
        start=start,
        end=start + timedelta(minutes=length),
        title=kw.get("title", key),
        detail="",
        href=f"/x/{key}",
        tone=kw.get("tone", 0),
        state="published",
        timed=kw.get("timed", True),
    )


def _week(items, anchor=date(2026, 11, 4), now=NOW):
    return build_week(items, anchor=anchor, zone=CAIRO, now=now)


def test_the_week_starts_on_saturday_and_moves_by_seven_days() -> None:
    assert week_start(date(2026, 11, 4)) == date(2026, 10, 31)  # Wed -> the Saturday before
    assert week_start(date(2026, 10, 31)) == date(2026, 10, 31)
    week = _week([])
    assert week.days[0].date == date(2026, 10, 31) and len(week.days) == 7
    assert week.previous == date(2026, 10, 24) and week.next == date(2026, 11, 7)
    assert [d.is_today for d in week.days].index(True) == 4


def test_a_wave_sits_in_its_rows_with_the_working_day_shown() -> None:
    week = _week([_item("a", 4, 9, 30, length=90)])
    assert (week.first_hour, week.last_hour) == (8, 18)  # the usual day, nothing outside it
    placed = week.days[4].items[0]
    assert placed.row == 7 and placed.span == 6  # 09:30 is 1.5 h after 08:00; 90 min
    assert placed.time_label == "09:30\u201311:00"


def test_early_and_late_waves_widen_the_hours() -> None:
    week = _week([_item("early", 2, 6, 45), _item("late", 3, 19, 0, length=120)])
    assert (week.first_hour, week.last_hour) == (6, 21)


def test_overlapping_waves_share_the_day_side_by_side() -> None:
    week = _week([_item("a", 4, 9, 0), _item("b", 4, 9, 30), _item("c", 4, 11, 0)])
    lanes = {p.item.key: (p.lane, p.lanes) for p in week.days[4].items}
    assert lanes["a"] == (0, 2) and lanes["b"] == (1, 2)
    assert lanes["c"] == (0, 1)  # after the overlap: the full width again


def test_waves_without_a_time_are_listed_for_their_day() -> None:
    week = _week([_item("loose", 5, 0, 0, timed=False)])
    assert week.days[5].items == [] and [i.key for i in week.days[5].untimed] == ["loose"]


def test_now_is_marked_on_today_only() -> None:
    week = _week([])
    assert week.days[4].now_row == 9  # 10:07 -> the 10:00-10:15 row
    assert all(d.now_row is None for d in week.days if not d.is_today)


def test_a_wave_past_midnight_is_cut_at_the_day_edge() -> None:
    week = _week([_item("night", 4, 23, 0, length=120)])
    first, second = week.days[4].items[0], week.days[5].items[0]
    assert first.ends_after and second.starts_before
    assert week.last_hour == 24 and week.first_hour == 0


def test_times_from_another_zone_are_shown_in_the_institutes() -> None:
    start = datetime(2026, 11, 4, 7, 0, tzinfo=UTC)  # 09:00 in Cairo (UTC+2 in November)
    item = CalendarItem("u", start, start + timedelta(hours=1), "u", "", "/", 0, "open")
    assert _week([item]).days[4].items[0].time_label == "09:00\u201310:00"


def test_items_outside_the_week_are_left_out() -> None:
    assert all(not d.items for d in _week([_item("next", 12, 9, 0)]).days)
