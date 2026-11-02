"""The week calendar's template exists once per app (separate template folders); the copies
must not drift apart."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_both_apps_draw_the_calendar_the_same_way() -> None:
    distributor = ROOT / "apps/distributor/src/distributor/web/templates/_calendar.html"
    master = ROOT / "apps/master/src/master/web/templates/_calendar.html"
    assert distributor.read_text() == master.read_text(), "copy one _calendar.html over the other"
