"""Every proctor-facing message, in one place."""

from master.signals import Signal

MESSAGES: dict[Signal, str] = {
    Signal.OK: "Done.",
    Signal.NOT_FOUND: "Not found.",
    Signal.NOT_ON_ROSTER: "Not on the roster. Check the ID, or add them at the desk.",
    Signal.WRONG_WAVE: "This student belongs to another wave.",
    Signal.SEAT_TAKEN: "That seat is already in use in this wave.",
    Signal.NO_FREE_SEAT: "No free seat in this wave.",
    Signal.UNKNOWN_SEAT: "There is no seat with that number in this lab.",
    Signal.WAVE_CODE_WRONG: "That code does not open this wave. Check it and type it again.",
    Signal.WAVE_STATE: "That action does not fit the wave's current state.",
    Signal.OUTSIDE_WINDOW: "This exam cannot be opened at this time (outside its date window).",
    Signal.ANOTHER_WAVE_RUNNING: "Another wave is still open. Close it first (no more starts): "
    "its students keep writing and their PCs free up for this wave as they finish.",
    Signal.STUDENTS_STILL_WRITING: "Some students are still writing. Wait until their time is up.",
    Signal.ALREADY_ON_ROSTER: "This student is already on the roster.",
    Signal.ALREADY_FINISHED: "This student has already finished.",
    Signal.NOT_CHECKED_IN: "This student is not checked in.",
    Signal.CSRF_FAILED: "This form expired. Reload the page and try again.",
    Signal.FORBIDDEN: "The admin screen only works from the proctor station.",
    Signal.SEAT_IN_USE: "Another PC already has that seat number.",
    Signal.PC_PENDING: "This PC is waiting for approval.",
    Signal.PC_OUT_OF_SERVICE: "This PC is out of service.",
}


def message(signal: str | None) -> str:
    if not signal:
        return ""
    try:
        return MESSAGES.get(Signal(signal), signal)
    except ValueError:
        return ""
