"""The student portal (lab-side port): the kiosk's files and its API. A PC is identified only by
its address -> seat (approved on the proctor screen's Lab PCs page). Students sign in with
their ID and exam password; the proctor can still check them in.

The kiosk is a display: it never decides time or locking. Every response carries the master's
view (state, remaining time); every write is checked here.
"""

import re
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from master.controllers.exam import ExamService
from master.controllers.pcs import PcService
from master.controllers.seat_access import COOKIE, COOKIE_PATH, SeatAccess
from master.enums import PcStatus
from master.metrics import HttpMetrics
from master.runtime import Runtime
from master.signals import Signal, SignalError
from master.web.common import SecurityHeaders, get_runtime
from master.web.portal_schemas import (
    AnswerSaved,
    AnswerWrite,
    PaperView,
    PortalStatus,
    SignalBody,
    SignIn,
    TimeView,
    strip_none,
)

KIOSK_DIR = Path(__file__).parent / "kiosk"  # built by `npm run build` (apps/kiosk)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_STATUS_FOR = {
    Signal.WRONG_SEAT: status.HTTP_403_FORBIDDEN,
    Signal.PC_PENDING: status.HTTP_403_FORBIDDEN,
    Signal.PC_OUT_OF_SERVICE: status.HTTP_403_FORBIDDEN,
    Signal.NOT_CHECKED_IN: status.HTTP_409_CONFLICT,
    Signal.WRONG_CREDENTIALS: status.HTTP_401_UNAUTHORIZED,
    Signal.SIGN_IN_AGAIN: status.HTTP_401_UNAUTHORIZED,
    Signal.TOO_MANY_ATTEMPTS: status.HTTP_429_TOO_MANY_REQUESTS,
    Signal.ALREADY_SIGNED_IN: status.HTTP_409_CONFLICT,
    Signal.SEAT_TAKEN: status.HTTP_409_CONFLICT,
    Signal.WAVE_NOT_OPEN: status.HTTP_409_CONFLICT,
    Signal.WAVE_NEEDS_CODE: status.HTTP_503_SERVICE_UNAVAILABLE,
    Signal.NOT_STARTED: status.HTTP_409_CONFLICT,
    Signal.ALREADY_FINISHED: status.HTTP_409_CONFLICT,
    Signal.TIME_UP: status.HTTP_409_CONFLICT,
    Signal.UNKNOWN_QUESTION: status.HTTP_404_NOT_FOUND,
    Signal.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    Signal.INVALID_ANSWER: status.HTTP_422_UNPROCESSABLE_CONTENT,
}
ERRORS = {code: {"model": SignalBody} for code in {401, 403, 404, 409, 422, 429, 503}}

router = APIRouter(prefix="/api/portal", tags=["Portal"], responses=ERRORS)


async def seat_of(request: Request, runtime: Runtime = Depends(get_runtime)) -> int:
    """The seat of the PC asking, known only by its address. A new PC on the lab network is
    recorded for the proctor to approve; until then (and when out of service) it gets nothing."""
    address = request.client.host if request.client else None
    runtime.lab.seen(address, runtime.clock.now())
    seat = runtime.lab.seat_for(address)
    if seat is not None:
        return seat
    status = runtime.lab.status_of(address)
    if status is None and address is not None:
        status = await PcService(runtime).note_unknown(address)
    if status is PcStatus.PENDING:
        raise SignalError(Signal.PC_PENDING)
    if status is PcStatus.OUT_OF_SERVICE:
        raise SignalError(Signal.PC_OUT_OF_SERVICE)
    raise SignalError(Signal.WRONG_SEAT)


def service(runtime: Runtime = Depends(get_runtime)) -> ExamService:
    return ExamService(runtime)


class StudentCookie(BaseHTTPMiddleware):
    """Writes a new student token (from a sign-in or a first request that bound the session)
    onto whatever response the route returns, pictures included."""

    def __init__(self, app: FastAPI, runtime: Runtime) -> None:
        super().__init__(app)
        self.runtime = runtime

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        token = getattr(request.state, "student_token", None)
        if token is not None:
            _set_student_cookie(response, self.runtime, token)
        return response


def _set_student_cookie(response: Response, runtime: Runtime, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=runtime.settings.STUDENT_TOKEN_HOURS * 3600,
        httponly=True,
        secure=runtime.settings.PORTAL_COOKIE_SECURE,
        samesite="strict",
        path=COOKIE_PATH,
    )


async def student_seat(
    request: Request,
    seat: int = Depends(seat_of),
    runtime: Runtime = Depends(get_runtime),
) -> int:
    """The seat, for calls that read or change the exam: only the browser holding the student's
    session token (or, before anyone holds it, the first request from this PC)."""
    allowed, new_token = await SeatAccess(runtime).check(seat, request.cookies.get(COOKIE))
    if not allowed:
        raise SignalError(Signal.SIGN_IN_AGAIN)
    request.state.student_token = new_token
    return seat


@router.get("/status", response_model=PortalStatus)
async def portal_status(
    request: Request,
    seat: int = Depends(seat_of),
    exam: ExamService = Depends(service),
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    allowed, new_token = await SeatAccess(runtime).check(seat, request.cookies.get(COOKIE))
    if not allowed:  # say so, without anything about the student or their exam
        view = await exam.portal_status(seat)
        keep = ("seat", "pc_address", "lab_id", "server_now")
        return strip_none({**{k: view.get(k) for k in keep}, "state": "sign_in_again"})
    request.state.student_token = new_token
    return strip_none(await exam.portal_status(seat))


@router.post("/sign-in", response_model=PortalStatus)
async def sign_in(
    body: SignIn,
    request: Request,
    seat: int = Depends(seat_of),
    exam: ExamService = Depends(service),
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    view = await exam.sign_in(seat, body.student_id, body.password)
    request.state.student_token = await SeatAccess(runtime).bind_after_sign_in(seat)
    return strip_none(view)


@router.post("/start", response_model=PortalStatus)
async def start(seat: int = Depends(student_seat), exam: ExamService = Depends(service)) -> dict:
    return strip_none(await exam.start(seat))


@router.get("/exam", response_model=PaperView)
async def paper(seat: int = Depends(student_seat), exam: ExamService = Depends(service)) -> dict:
    return await exam.paper(seat)


@router.put("/answers/{question_id}", response_model=AnswerSaved)
async def save_answer(
    question_id: str,
    request: Request,
    seat: int = Depends(student_seat),
    exam: ExamService = Depends(service),
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    claimed = request.headers.get("content-length")
    if claimed is None or not claimed.isdigit() or int(claimed) > runtime.settings.ANSWER_MAX_BYTES:
        raise SignalError(Signal.INVALID_ANSWER, "answer too large or no Content-Length")
    body = AnswerWrite.model_validate_json(await request.body())
    outcome = await exam.save_answer(
        seat, question_id, body.seq, body.answer.model_dump(mode="json")
    )
    return {
        "signal": outcome.signal.value,
        "seq": outcome.seq,
        "remaining_ms": outcome.remaining_ms,
    }


@router.get("/time", response_model=TimeView)
async def time(seat: int = Depends(student_seat), exam: ExamService = Depends(service)) -> dict:
    view = await exam.portal_status(seat)
    return strip_none({k: view.get(k) for k in ("state", "remaining_ms", "deadline", "server_now")})


@router.post("/submit", response_model=PortalStatus)
async def submit(seat: int = Depends(student_seat), exam: ExamService = Depends(service)) -> dict:
    return strip_none(await exam.submit(seat))


@router.get("/images/{digest}", response_class=Response)
async def image(
    digest: str, seat: int = Depends(student_seat), exam: ExamService = Depends(service)
) -> Response:
    if not SHA256_RE.fullmatch(digest):
        raise SignalError(Signal.NOT_FOUND)
    media_type, data = await exam.image(seat, digest)
    return Response(data, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})


NOT_BUILT = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Momtahan</title>
<body><h1>The kiosk is not built</h1><p>Run <code>npm run build</code> in the repository, then
reload. The portal API is running.</p></body></html>"""


def create_portal_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Momtahan portal", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.add_middleware(SecurityHeaders)
    app.add_middleware(StudentCookie, runtime=runtime)
    app.add_middleware(HttpMetrics, listener="portal")  # outermost: times refusals too
    app.include_router(router)

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"signal": Signal.OK.value}

    assets = KIOSK_DIR / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="kiosk-assets")

    @app.get("/", include_in_schema=False)
    async def kiosk() -> Response:
        index = KIOSK_DIR / "index.html"
        if not index.is_file():
            return HTMLResponse(NOT_BUILT, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
        return FileResponse(index, headers={"Cache-Control": "no-store"})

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


def portal_openapi() -> dict:
    """The contract the kiosk is generated from (`uv run python -m master.web.portal_app`)."""
    app = FastAPI(title="Momtahan portal", version="1")
    app.include_router(router)
    return app.openapi()


if __name__ == "__main__":
    import json
    import sys

    sys.stdout.write(json.dumps(portal_openapi(), indent=2, sort_keys=True) + "\n")
