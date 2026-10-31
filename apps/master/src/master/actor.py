"""Who is acting in the current request: the signed-in proctor's username, recorded on every event
the request causes (so the results file shows who opened, closed and sealed each wave)."""

from contextvars import ContextVar

current_proctor: ContextVar[str | None] = ContextVar("current_proctor", default=None)
