"""The proctor reads events as sentences; Arabic names can't scramble them."""

from master.web.messages import event_text


def test_events_read_as_sentences_with_names_isolated() -> None:
    name = "سارة محمود"
    text = event_text("session_locked", 1, {"student_id": "2026401"}, {"2026401": name})
    assert text == f"Time ran out for \u2068{name}\u2069 (2026401)"
    assert event_text("checked_in", 1, {"student_id": "x9", "seat": 3, "by": "student"}, {}) == (
        "x9 signed in at PC-03"
    )
    assert "by the proctor" in event_text(
        "checked_in", 1, {"student_id": "x9", "seat": 3, "by": "proctor"}, {}
    )
    assert event_text("wave_closing", 2, {}, {}) == "Wave 2 closed: no new starts"
    assert event_text("something_new", None, None, {}) == "Something new"  # never a raw code
