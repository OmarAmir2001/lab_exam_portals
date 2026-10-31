"""The coordinator's overview: what needs attention and what is coming up (pure logic)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as N

from distributor.controllers.admin import _attention, _upcoming
from distributor.enums import ExamStatus

NOW = datetime(2026, 11, 2, 8, tzinfo=UTC)
DAY = timedelta(days=1)


def _exam(exam_id, status, start, end, title=None):
    return N(id=exam_id, title=title or exam_id, status=status, valid_from=start, valid_until=end)


def test_attention_lists_missing_results_unpublished_exams_and_unready_labs() -> None:
    active = [
        (_exam("old", ExamStatus.PUBLISHED, NOW - 3 * DAY, NOW - DAY), "CS101", "Midterm"),
        (_exam("built", ExamStatus.BUILT, NOW, NOW + DAY), "CS101", "Midterm"),
        (_exam("draft", ExamStatus.DRAFT, NOW, NOW + DAY), "CS101", "Midterm"),
        (_exam("done", ExamStatus.PUBLISHED, NOW - 3 * DAY, NOW - DAY), "CS101", "Midterm"),
    ]
    facts = {
        "old": (2, 1, None, []),
        "built": (1, 0, None, []),
        "draft": (0, 0, None, []),
        "done": (2, 2, None, []),
    }
    labs = [
        (N(id="lab-1", removed_at=None, pcs_reported_at=None, seat_count=30), object()),
        (N(id="lab-2", removed_at=None, pcs_reported_at=NOW, seat_count=30), None),
        (N(id="lab-3", removed_at=NOW, pcs_reported_at=None, seat_count=30), None),
    ]
    items = _attention(active, facts, labs, NOW)
    texts = [i.text for i in items]
    assert items[0].severity == "danger" and "old: 1 of 2 waves have sent no results" in texts[0]
    assert any("built is built but not published" in t for t in texts)
    assert any("draft is a draft" in t for t in texts)
    assert any("lab-2's master isn't enrolled" in t for t in texts)
    assert any("Lab lab-1 hasn't reported its working PCs" in t for t in texts)
    assert not any("done" in t or "lab-3" in t for t in texts)  # complete / removed: nothing to do


def test_upcoming_shows_this_week_soonest_first_with_planned_times() -> None:
    planned = NOW + 2 * DAY
    active = [
        (_exam("later", ExamStatus.PUBLISHED, NOW + 3 * DAY, NOW + 4 * DAY), "IS201", "Quiz"),
        (_exam("now", ExamStatus.PUBLISHED, NOW - DAY, NOW + DAY), "CS101", "Midterm"),
        (_exam("timed", ExamStatus.BUILT, NOW + DAY, NOW + 5 * DAY), "CS101", "Final"),
        (_exam("far", ExamStatus.PUBLISHED, NOW + 30 * DAY, NOW + 31 * DAY), "CS101", "Final"),
        (_exam("draft", ExamStatus.DRAFT, NOW, NOW + DAY), "CS101", "Final"),
    ]
    facts = {"timed": (2, 0, planned, ["lab-1"])}
    rows = _upcoming(active, facts, NOW)
    assert [u.exam.id for u in rows] == ["now", "timed", "later"]
    assert rows[0].running and rows[1].timed and rows[1].starts == planned
