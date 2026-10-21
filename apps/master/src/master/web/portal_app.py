"""The student portal API (lab-side port). A PC is identified only by its address -> seat.

The portal is a display: it never decides time or locking. Every response carries the
master's view (state, remaining time); every write is checked here.
"""

from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from master.controllers.exam import ExamService
from master.runtime import Runtime
from master.signals import Signal, SignalError
from master.web.common import SecurityHeaders, get_runtime

MAX_SEQ = 10**9

_STATUS_FOR = {
    Signal.WRONG_SEAT: status.HTTP_403_FORBIDDEN,
    Signal.NOT_CHECKED_IN: status.HTTP_409_CONFLICT,
    Signal.WAVE_NOT_OPEN: status.HTTP_409_CONFLICT,
    Signal.WAVE_NEEDS_CODE: status.HTTP_503_SERVICE_UNAVAILABLE,
    Signal.NOT_STARTED: status.HTTP_409_CONFLICT,
    Signal.ALREADY_FINISHED: status.HTTP_409_CONFLICT,
    Signal.TIME_UP: status.HTTP_409_CONFLICT,
    Signal.UNKNOWN_QUESTION: status.HTTP_404_NOT_FOUND,
    Signal.INVALID_ANSWER: status.HTTP_422_UNPROCESSABLE_CONTENT,
}

router = APIRouter(prefix="/api/portal", tags=["Portal"])


class AnswerWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seq: int = Field(ge=1, le=MAX_SEQ, description="per-student counter; higher wins")
    answer: dict[str, Any]


def seat_of(request: Request, runtime: Runtime = Depends(get_runtime)) -> int:
    seat = runtime.lab.seat_for(request.client.host if request.client else None)
    if seat is None:
        raise SignalError(Signal.WRONG_SEAT)
    return seat


def service(runtime: Runtime = Depends(get_runtime)) -> ExamService:
    return ExamService(runtime)


@router.get("/status")
async def portal_status(seat: int = Depends(seat_of), exam: ExamService = Depends(service)) -> dict:
    return await exam.portal_status(seat)


@router.post("/start")
async def start(seat: int = Depends(seat_of), exam: ExamService = Depends(service)) -> dict:
    return await exam.start(seat)


@router.get("/exam")
async def paper(seat: int = Depends(seat_of), exam: ExamService = Depends(service)) -> dict:
    return await exam.paper(seat)


@router.put("/answers/{question_id}")
async def save_answer(
    question_id: str,
    request: Request,
    seat: int = Depends(seat_of),
    exam: ExamService = Depends(service),
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    claimed = request.headers.get("content-length")
    if claimed is None or not claimed.isdigit() or int(claimed) > runtime.settings.ANSWER_MAX_BYTES:
        raise SignalError(Signal.INVALID_ANSWER, "answer too large or no Content-Length")
    body = AnswerWrite.model_validate_json(await request.body())
    outcome = await exam.save_answer(seat, question_id, body.seq, body.answer)
    return {
        "signal": outcome.signal.value,
        "seq": outcome.seq,
        "remaining_ms": outcome.remaining_ms,
    }


@router.get("/time")
async def time(seat: int = Depends(seat_of), exam: ExamService = Depends(service)) -> dict:
    view = await exam.portal_status(seat)
    return {k: view.get(k) for k in ("state", "remaining_ms", "deadline", "server_now")}


@router.post("/submit")
async def submit(seat: int = Depends(seat_of), exam: ExamService = Depends(service)) -> dict:
    return await exam.submit(seat)


def create_portal_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Lab exam portal", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.add_middleware(SecurityHeaders)
    app.include_router(router)

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"signal": Signal.OK.value}

    @app.exception_handler(SignalError)
    async def _signal(request: Request, exc: SignalError) -> Response:
        return JSONResponse(
            {"signal": exc.signal.value},
            status_code=_STATUS_FOR.get(exc.signal, status.HTTP_400_BAD_REQUEST),
        )

    @app.exception_handler(ValidationError)
    async def _invalid(request: Request, exc: ValidationError) -> Response:
        return JSONResponse(
            {"signal": Signal.INVALID_ANSWER.value},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    return app
