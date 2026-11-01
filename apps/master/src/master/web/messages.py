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
    Signal.BACKUP_FAILED: "The backup copy failed its check and was not kept. Try again; if it "
    "fails again, the backup disk may be failing: call lab IT. The exam itself is not affected.",
}


def message(signal: str | None) -> str:
    if not signal:
        return ""
    try:
        return MESSAGES.get(Signal(signal), signal)
    except ValueError:
        return ""


# What the proctor reads in "Recent events": a sentence, never an internal code.
EVENT_TEXT: dict[str, str] = {
    "package_imported": "Exam package arrived from the distributor",
    "package_rejected": "A package file was refused (see the distributor link)",
    "package_superseded": "A rebuilt package replaced the earlier one",
    "wave_opened": "Wave {wave} opened",
    "wave_code_wrong": "A wrong code was typed for wave {wave}",
    "wave_reopened": "Wave {wave} code entered again after a restart",
    "wave_closing": "Wave {wave} closed: no new starts",
    "wave_sealed": "Wave {wave} results sealed",
    "checked_in": "{student} signed in at PC-{seat}",
    "checked_in_proctor": "{student} checked in at PC-{seat} by the proctor",
    "sign_in_failed": "Wrong ID or password at PC-{seat}",
    "seat_moved": "{student} moved from PC-{from_seat} to PC-{to_seat}",
    "pc_reconnected": "{student}'s exam reconnected to PC-{seat}",
    "roster_added": "{student} added to wave {wave} at the desk",
    "session_started": "{student} started",
    "session_submitted": "{student} submitted",
    "session_locked": "Time ran out for {student}",
    "results_uploaded": "Wave {wave} results sent to the distributor",
    "results_acknowledged": "The distributor confirmed wave {wave} results",
    "results_resend": "Sealed results set to be sent to the distributor again (lab IT)",
    "sync_failed": "Couldn't reach the distributor (it retries on its own)",
    "clock_jump": "This computer's clock jumped (the exam timer ignores it)",
    "clock_behind_floor": "This computer's clock was behind (the exam timer ignores it)",
    "backup": "Database backed up",
    "pc_seen": "A new PC appeared on the lab network: approve it on Lab PCs",
    "pc_approved": "PC approved",
    "pc_changed": "A PC's seat number changed",
    "pc_removed": "A PC was removed",
}


def event_text(kind: str, wave: int | None, detail: dict | None, names: dict[str, str]) -> str:
    detail = detail or {}
    if kind == "checked_in" and detail.get("by") == "proctor":
        kind = "checked_in_proctor"
    template = EVENT_TEXT.get(kind)
    if template is None:
        return kind.replace("_", " ").capitalize()
    student_id = str(detail.get("student_id") or "")
    name = names.get(student_id)
    values = {
        "wave": wave if wave is not None else "?",
        # isolate names (often Arabic) so they can't reorder the English sentence around them
        "student": f"\u2068{name}\u2069 ({student_id})" if name else (student_id or "A student"),
        "seat": f"{int(detail['seat']):02d}" if str(detail.get("seat", "")).isdigit() else "?",
        "from_seat": f"{int(detail['from_seat']):02d}"
        if str(detail.get("from_seat", "")).isdigit()
        else "?",
        "to_seat": f"{int(detail['to_seat']):02d}"
        if str(detail.get("to_seat", "")).isdigit()
        else "?",
    }
    return template.format(**values)
