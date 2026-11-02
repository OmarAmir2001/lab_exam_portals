"""Every user-visible string for outcome codes, in one place (so the UI can be translated)."""

from distributor.signals import Signal

MESSAGES: dict[Signal, str] = {
    Signal.BAD_CREDENTIALS: "Wrong username or password.",
    Signal.PROCTOR_ACCOUNT: "This is a proctor account: sign in on your lab's proctor screen.",
    Signal.PASSWORD_WRONG: (
        "That password is wrong. After a few wrong tries you are signed out and sign-in is "
        "locked for a while."
    ),
    Signal.TOO_MANY_ATTEMPTS: "Too many failed sign-ins. Wait 15 minutes and try again.",
    Signal.NOT_SIGNED_IN: "Please sign in.",
    Signal.CSRF_FAILED: "This form expired. Reload the page and try again.",
    Signal.NETWORK_NOT_ALLOWED: "This page is only available on the institute network.",
    Signal.NOT_FOUND: "Not found, or not one of your subjects.",
    Signal.UPLOAD_TOO_LARGE: "The file is too large.",
    Signal.UPLOAD_WRONG_TYPE: "Upload the .xlsx template, and optionally a .zip of pictures.",
    Signal.UPLOAD_NOT_PENDING: "This upload was already approved or discarded.",
    Signal.UPLOAD_HAS_NO_QUESTIONS: "This upload has no valid questions to approve.",
    Signal.UPLOAD_APPROVED: "The questions were added to the bank.",
    Signal.UPLOAD_DISCARDED: "The upload was discarded. Nothing was added to the bank.",
    Signal.NO_TYPES_CHOSEN: "Tick at least one question type.",
    Signal.RECIPE_INVALID: "Some rules are not valid. Check the highlighted rows.",
    Signal.RECIPE_NAME_TAKEN: "A recipe with this name already exists for this subject.",
    Signal.RECIPE_LOCKED: "Approved recipes cannot be changed. Save a copy under a new name.",
    Signal.RECIPE_TOO_THIN: "The bank cannot fill this recipe yet. See the check below.",
    Signal.RECIPE_SAVED: "Recipe saved as a draft.",
    Signal.RECIPE_APPROVED: "Recipe approved. Exams can now be built from it.",
    Signal.SYNC_UNAUTHORIZED: "unauthorized",
    Signal.SYNC_REPLAYED: "replayed",
    Signal.SYNC_RATE_LIMITED: "rate limited",
    Signal.RESULTS_TOO_LARGE: "results too large",
    Signal.RESULTS_REJECTED: "results rejected",
    Signal.MARKING_FAILED: (
        "These results refer to a question version the bank does not hold, so no marks were "
        "computed. Nothing was changed. Tell the system administrator."
    ),
    Signal.RESULTS_CONFLICT: "results conflict",
    Signal.OK: "OK",
    Signal.NOT_READY: "Not ready",
}

QUESTION_TYPE_LABELS = {
    "mcq": "Multiple choice",
    "true_false": "True / false",
    "word_bank": "Complete the missing (word bank)",
}


def message(signal: Signal | str | None) -> str:
    if signal is None:
        return ""
    try:
        return MESSAGES[Signal(signal)]
    except ValueError:
        return ""
