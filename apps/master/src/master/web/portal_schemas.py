"""The portal API contract. The kiosk's TypeScript types are generated from these models
(OpenAPI), and a test fails if the committed schema drifts from them."""

from typing import Any, Literal

from exam_core.questions import PublicQuestion, StudentAnswer
from pydantic import BaseModel, ConfigDict, Field

PortalState = Literal[
    "idle", "checked_in", "started", "submitted", "locked_by_timeout", "sign_in_again"
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PortalStatus(_Model):
    seat: int
    pc_address: str
    lab_id: str
    server_now: str
    state: PortalState
    student_id: str | None = None
    student_name: str | None = None
    exam_title: str | None = None
    subject: str | None = None
    duration_seconds: int | None = None
    question_count: int | None = None  # how many questions each student's paper has
    wave: int | None = None
    wave_open: bool = False
    remaining_ms: int | None = None
    deadline: str | None = None


class SavedAnswer(_Model):
    answer: StudentAnswer
    seq: int


class PaperView(_Model):
    questions: list[PublicQuestion]
    answers: dict[str, SavedAnswer]
    last_seq: int
    remaining_ms: int
    deadline: str | None
    server_now: str


class SignIn(_Model):
    student_id: str = Field(max_length=64)
    password: str = Field(max_length=200, description="checked on the master, never stored")


class AnswerWrite(_Model):
    seq: int = Field(ge=1, le=10**9, description="per-student counter; higher wins")
    answer: StudentAnswer


class AnswerSaved(_Model):
    signal: Literal["saved", "stale"]
    seq: int
    remaining_ms: int


class TimeView(_Model):
    state: PortalState
    remaining_ms: int | None = None
    deadline: str | None = None
    server_now: str


class SignalBody(_Model):
    """Every refusal: a stable code the kiosk maps to a message."""

    signal: str


def strip_none(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v is not None}
