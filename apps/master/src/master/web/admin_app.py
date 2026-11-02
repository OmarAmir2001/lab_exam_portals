"""The proctor's admin UI (Jinja2 + HTMX), on its own port, answering only to the proctor station.

Protection: the address allowlist (the proctor station), plus a per-process CSRF token and an
Origin check on every form, so a web page opened on that PC cannot drive the admin port.
"""

import ipaddress
import logging
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from exam_core.calendar import CalendarItem, build_week
from fastapi import APIRouter, Depends, FastAPI, Form, Query, Request, status
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from master.actor import current_proctor as current_proctor_var
from master.controllers.backup import BackupError, backup_database
from master.controllers.exam import ExamService
from master.controllers.pcs import PcService
from master.controllers.proctors import ProctorService, ProctorSignedIn
from master.enums import EventKind, PcStatus
from master.metrics import HttpMetrics
from master.models.repositories import EventRepo, OutboxRepo, PackageRepo
from master.runtime import Runtime
from master.signals import Signal, SignalError
from master.web.common import SecurityHeaders, get_runtime
from master.web.messages import MESSAGES, event_text, message

HERE = Path(__file__).parent
logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(message=message, event_text=event_text)
UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})

PROCTOR_COOKIE = "proctor_session"


class LoginRequired(Exception):
    def __init__(self, next_path: str) -> None:
        super().__init__(next_path)
        self.next_path = next_path


async def current_proctor(
    request: Request, runtime: Runtime = Depends(get_runtime)
) -> ProctorSignedIn:
    """Every proctor page needs a signed-in proctor: a genuine JWT naming a live session."""
    signed_in = await ProctorService(runtime).resolve(request.cookies.get(PROCTOR_COOKIE))
    if signed_in is None:
        raise LoginRequired(
            request.url.path + (f"?{request.url.query}" if request.url.query else "")
        )
    request.state.proctor = signed_in
    current_proctor_var.set(signed_in.username)  # recorded on the events this request causes
    return signed_in


router = APIRouter(tags=["Proctor"], dependencies=[Depends(current_proctor)])
public = APIRouter(tags=["Proctor sign-in"])


class ProctorOnly(BaseHTTPMiddleware):
    def __init__(self, app: FastAPI, runtime: Runtime) -> None:
        super().__init__(app)
        self.allowed = set(runtime.settings.ADMIN_ALLOWED_ADDRESSES)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        host = request.client.host if request.client else ""
        try:
            allowed = ipaddress.ip_address(host) in self.allowed
        except ValueError:
            allowed = False
        if not allowed:
            return PlainTextResponse(message(Signal.FORBIDDEN), status.HTTP_403_FORBIDDEN)
        if request.method in UNSAFE:
            origin = request.headers.get("origin")
            if origin is not None and origin.split("://", 1)[-1] != request.headers.get("host"):
                return PlainTextResponse(message(Signal.CSRF_FAILED), status.HTTP_403_FORBIDDEN)
        return await call_next(request)


async def require_csrf(
    request: Request, proctor: ProctorSignedIn = Depends(current_proctor)
) -> None:
    """Forms carry the token of the proctor's own session (in the page and the htmx header)."""
    given = request.headers.get("X-CSRF-Token")
    if given is None:
        value = (await request.form()).get("csrf_token")
        given = value if isinstance(value, str) else None
    if given is None or not secrets.compare_digest(given, proctor.csrf_token):
        raise SignalError(Signal.CSRF_FAILED)


def _back(
    done: Signal | None = None,
    error: SignalError | None = None,
    wave: str | None = None,
    path: str = "/",
) -> Response:
    params = {"w": wave} if wave else {}
    if error is not None:
        params["error"] = error.signal.value
    elif done is not None:
        params["done"] = done.value
    query = urlencode(params)
    return RedirectResponse(f"{path}?{query}" if query else path, status.HTTP_303_SEE_OTHER)


async def _context(request: Request, runtime: Runtime) -> dict[str, Any]:
    exam = ExamService(runtime)
    async with runtime.db.reader() as session:
        outbox = await OutboxRepo(session).all()
        events = await EventRepo(session).latest(25)
        rejections = await PackageRepo(session).rejections(5)
    exams = await exam.overview()
    return {
        "runtime": runtime,
        "csrf_token": request.state.proctor.csrf_token,
        "proctor": request.state.proctor,
        "exams": exams,
        "outbox": outbox,
        "events": events,
        "names": {r.student_id: r.name for e in exams for w in e["waves"] for r in w["roster"]},
        "rejections": rejections,
        "now": runtime.clock.now(),
        "seats": sorted(runtime.lab.seats),
        "pending_pcs": _pending(runtime),
        "message": message,
    }


def _safe_next(path: str | None) -> str:
    """Only our own pages: a path, never another site (//host or a full URL)."""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/"
    return path


@public.get("/login")
async def login_page(
    request: Request,
    next: str | None = Query(None, max_length=300),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return templates.TemplateResponse(
        request, "login.html", {"runtime": runtime, "next": _safe_next(next), "error": None}
    )


def _login_hint(username: str) -> str | None:
    """A name typed instead of a username (usernames have no spaces): say so. This reveals
    nothing about which accounts exist."""
    return "name_not_username" if " " in username.strip() else None


@public.post("/login")
async def login(
    request: Request,
    username: str = Form(max_length=64),
    password: str = Form(max_length=256),
    next: str = Form("/", max_length=300),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    address = request.client.host if request.client else "unknown"
    try:
        token, _ = await ProctorService(runtime).sign_in(username, password, address)
    except SignalError as exc:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "runtime": runtime,
                "next": _safe_next(next),
                "error": exc.signal.value,
                "hint": _login_hint(username),
                "username": username,
            },
            status_code=status.HTTP_429_TOO_MANY_REQUESTS
            if exc.signal is Signal.TOO_MANY_ATTEMPTS
            else status.HTTP_401_UNAUTHORIZED,
        )
    response = RedirectResponse(_safe_next(next), status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        PROCTOR_COOKIE,
        token,
        max_age=runtime.settings.PROCTOR_SESSION_HOURS * 3600,
        httponly=True,
        secure=runtime.settings.PROCTOR_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return response


@router.post("/logout", dependencies=[Depends(require_csrf)])
async def logout(
    proctor: ProctorSignedIn = Depends(current_proctor), runtime: Runtime = Depends(get_runtime)
) -> Response:
    await ProctorService(runtime).sign_out(proctor)
    response = RedirectResponse("/login", status.HTTP_303_SEE_OTHER)
    response.delete_cookie(
        PROCTOR_COOKIE, path="/", secure=runtime.settings.PROCTOR_COOKIE_SECURE, httponly=True
    )
    return response


def _pending(runtime: Runtime) -> int:
    return sum(r.status is PcStatus.PENDING for r in runtime.lab.pcs.values())


def _to_pcs() -> Response:
    return RedirectResponse(
        f"/pcs?{urlencode({'done': Signal.OK.value})}", status.HTTP_303_SEE_OTHER
    )


@router.get("/pcs")
async def pcs_page(
    request: Request, done: str | None = None, runtime: Runtime = Depends(get_runtime)
) -> Response:
    """Lab PCs: approve new ones, give seats, take broken ones out of service."""
    return _pcs_page(request, runtime, done=done)


def _pcs_page(
    request: Request, runtime: Runtime, *, done: str | None = None, error: SignalError | None = None
) -> Response:
    lab = runtime.lab
    rows = sorted(
        lab.pcs.values(), key=lambda r: (r.status.value != "pending", r.seat or 0, str(r.address))
    )
    return templates.TemplateResponse(
        request,
        "pcs.html",
        {
            "runtime": runtime,
            "csrf_token": request.state.proctor.csrf_token,
            "proctor": request.state.proctor,
            "page": "pcs",
            "pcs": rows,
            "last_seen": lab.last_seen,
            "next_seat": PcService(runtime).next_free_seat(),
            "now": runtime.clock.now(),
            "seats": sorted(lab.seats),
            "pending_pcs": _pending(runtime),
            "networks": [str(n) for n in lab.networks],
            "done": done,
            "error": error.signal.value if error else None,
            "detail": error.detail if error else None,
            "message": message,
        },
        status_code=status.HTTP_400_BAD_REQUEST if error else status.HTTP_200_OK,
    )


async def _pc_action(request: Request, runtime: Runtime, work: Any) -> Response:
    try:
        await work
    except SignalError as exc:
        return _pcs_page(request, runtime, error=exc)
    return _to_pcs()


@router.post("/pcs/approve", dependencies=[Depends(require_csrf)])
async def approve_pc(
    request: Request,
    address: str = Form(max_length=64),
    seat: int = Form(ge=1, le=500),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _pc_action(request, runtime, PcService(runtime).approve(address, seat))


@router.post("/pcs/seat", dependencies=[Depends(require_csrf)])
async def pc_seat(
    request: Request,
    address: str = Form(max_length=64),
    seat: int = Form(ge=1, le=500),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _pc_action(request, runtime, PcService(runtime).set_seat(address, seat))


@router.post("/pcs/status", dependencies=[Depends(require_csrf)])
async def pc_status(
    request: Request,
    address: str = Form(max_length=64),
    pc_status: PcStatus = Form(alias="status"),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _pc_action(request, runtime, PcService(runtime).set_status(address, pc_status))


@router.post("/pcs/remove", dependencies=[Depends(require_csrf)])
async def remove_pc(
    request: Request,
    address: str = Form(max_length=64),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _pc_action(request, runtime, PcService(runtime).remove(address))


RUNNING = ("open", "closing")
WAITING = ("scheduled",)
FINISHED = ("sealed", "exported", "acknowledged")


def wave_days(exams: list[dict[str, Any]], zone: ZoneInfo, now: datetime) -> list[dict[str, Any]]:
    """The waves grouped by local day, so the proctor sees which are today's. A wave's day is
    when it opened, else its planned start (from the package), else the package's first day.
    Past days whose waves are all finished are marked `past` (shown folded)."""
    today = now.astimezone(zone).date()
    names = {
        today: "Today",
        today + timedelta(days=1): "Tomorrow",
        today - timedelta(days=1): "Yesterday",
    }
    groups: dict[date, list[dict[str, Any]]] = {}
    for e in exams:
        planned = {w.number: w.scheduled_start for w in e["meta"].waves}
        for w in e["waves"]:
            wave = w["wave"]
            timed = wave.opened_at or planned.get(wave.number)
            when = (timed or e["package"].valid_from).astimezone(zone)
            groups.setdefault(when.date(), []).append(
                {"exam": e, "wave": w, "time": when.strftime("%H:%M") if timed else None}
            )
    days = []
    for day in sorted(groups):
        items = sorted(
            groups[day],
            key=lambda i: (
                i["time"] is None,  # timed waves first, by time; then the rest in wave order
                i["time"] or "",
                i["exam"]["package"].exam_id,
                i["wave"]["wave"].number,
            ),
        )
        days.append(
            {
                "label": f"{names[day]} · {day:%a %d %b}" if day in names else f"{day:%a %d %b %Y}",
                "today": day == today,
                "past": day < today
                and all(i["wave"]["wave"].state.value in FINISHED for i in items),
                "entries": items,
            }
        )
    return days


CALENDAR_STATE = {"scheduled": "planned", "open": "live", "closing": "live"}  # else "done"


def calendar_items(exams: list[dict[str, Any]]) -> list[CalendarItem]:
    """Each wave as a calendar block: its planned start (or when it opened, if it had no plan)
    for the exam's duration; waves with neither are listed on the package's first day."""
    items = []
    for tone, e in enumerate(exams):
        meta, package = e["meta"], e["package"]
        planned = {w.number: w.scheduled_start for w in meta.waves}
        length = timedelta(seconds=meta.duration_seconds)
        for w in e["waves"]:
            wave = w["wave"]
            start = planned.get(wave.number) or wave.opened_at
            items.append(
                CalendarItem(
                    key=f"{package.package_id}:{wave.number}",
                    start=start or package.valid_from,
                    end=(start or package.valid_from) + length,
                    title=meta.exam_title,
                    detail=f"Wave {wave.number} · {len(w['roster'])} students",
                    href=f"/?w={package.package_id}:{wave.number}",
                    tone=tone,
                    state=CALENDAR_STATE.get(wave.state.value, "done"),
                    timed=start is not None,
                )
            )
    return items


def select_wave(exams: list[dict[str, Any]], wanted: str | None) -> tuple[Any, Any] | None:
    """The wave the screen shows: the one asked for, else a running one, else the next one."""
    pairs = [(e, w) for e in exams for w in e["waves"]]
    if wanted:
        for e, w in pairs:
            if f"{e['package'].package_id}:{w['wave'].number}" == wanted:
                return e, w
    for states in (("open",), ("closing",), WAITING):  # rolling: the open wave first
        for e, w in pairs:
            if w["wave"].state.value in states:
                return e, w
    return pairs[-1] if pairs else None


@router.get("/")
async def dashboard(
    request: Request,
    done: str | None = None,
    error: str | None = None,
    w: str | None = Query(None, max_length=48),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    ctx = await _context(request, runtime)
    selected = select_wave(ctx["exams"], w)
    days = wave_days(ctx["exams"], runtime.settings.zone, runtime.clock.now())
    for day in days:
        day["selected"] = selected is not None and any(
            i["wave"] is selected[1] for i in day["entries"]
        )
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {**ctx, "done": done, "error": error, "selected": selected, "days": days},
    )


@router.get("/schedule")
async def schedule(
    request: Request, done: str | None = None, runtime: Runtime = Depends(get_runtime)
) -> Response:
    """Every wave on this master, by day."""
    ctx = await _context(request, runtime)
    days = wave_days(ctx["exams"], runtime.settings.zone, runtime.clock.now())
    return templates.TemplateResponse(
        request, "schedule.html", {**ctx, "days": days, "done": done, "error": None}
    )


@router.get("/calendar")
async def calendar(
    request: Request, week: date | None = None, runtime: Runtime = Depends(get_runtime)
) -> Response:
    """This lab's waves on a week calendar."""
    ctx = await _context(request, runtime)
    now = runtime.clock.now()
    zone = runtime.settings.zone
    plan = build_week(
        calendar_items(ctx["exams"]),
        anchor=week or now.astimezone(zone).date(),
        zone=zone,
        now=now,
    )
    return templates.TemplateResponse(
        request, "calendar.html", {**ctx, "week": plan, "done": None, "error": None}
    )


@router.get("/system")
async def system(
    request: Request,
    done: str | None = None,
    error: str | None = None,
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    """The link to the distributor, results waiting for a receipt, backups."""
    ctx = await _context(request, runtime)
    return templates.TemplateResponse(request, "system.html", {**ctx, "done": done, "error": error})


@router.get("/live/{package_id}/{wave}")
async def live(
    request: Request, package_id: str, wave: int, runtime: Runtime = Depends(get_runtime)
) -> Response:
    """HTMX: one wave's counts and people table. Only this refreshes, never the forms, so a
    proctor typing or scanning a student ID never loses what they typed."""
    for exam in await ExamService(runtime).overview():
        if exam["package"].package_id != package_id:
            continue
        for w in exam["waves"]:
            if w["wave"].number == wave:
                return templates.TemplateResponse(
                    request, "partials/seat_matrix.html", {"w": w, "oob": True}
                )
    raise SignalError(Signal.NOT_FOUND)


async def _act(runtime: Runtime, done: Signal, work: Any, wave: str | None = None) -> Response:
    try:
        await work(ExamService(runtime))
    except SignalError as exc:
        return _back(error=exc, wave=wave)
    return _back(done, wave=wave)


@router.post("/waves/open", dependencies=[Depends(require_csrf)])
async def open_wave(
    package_id: str = Form(max_length=32),
    wave: int = Form(ge=1),
    code: str = Form(max_length=40),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _act(
        runtime, Signal.OK, lambda s: s.open_wave(package_id, wave, code), f"{package_id}:{wave}"
    )


@router.post("/waves/close", dependencies=[Depends(require_csrf)])
async def close_wave(
    package_id: str = Form(max_length=32),
    wave: int = Form(ge=1),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _act(
        runtime, Signal.OK, lambda s: s.close_wave(package_id, wave), f"{package_id}:{wave}"
    )


@router.post("/waves/seal", dependencies=[Depends(require_csrf)])
async def seal_wave(
    package_id: str = Form(max_length=32),
    wave: int = Form(ge=1),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _act(
        runtime, Signal.OK, lambda s: s.seal_wave(package_id, wave), f"{package_id}:{wave}"
    )


@router.post("/checkin", dependencies=[Depends(require_csrf)])
async def check_in(
    package_id: str = Form(max_length=32),
    student_id: str = Form(max_length=32),
    seat: str = Form(""),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    chosen = int(seat) if seat.strip().isdigit() else None
    return await _act(runtime, Signal.OK, lambda s: s.check_in(package_id, student_id, chosen))


@router.post("/move", dependencies=[Depends(require_csrf)])
async def move(
    package_id: str = Form(max_length=32),
    student_id: str = Form(max_length=32),
    seat: int = Form(ge=1),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _act(runtime, Signal.OK, lambda s: s.move_seat(package_id, student_id, seat))


@router.post("/roster/add", dependencies=[Depends(require_csrf)])
async def add_student(
    package_id: str = Form(max_length=32),
    student_id: str = Form(max_length=32),
    name: str = Form(max_length=200),
    wave: int = Form(ge=1),
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    return await _act(
        runtime, Signal.OK, lambda s: s.add_to_roster(package_id, student_id, name, wave)
    )


@router.post("/sync", dependencies=[Depends(require_csrf)])
async def sync_now(request: Request, runtime: Runtime = Depends(get_runtime)) -> Response:
    trigger = getattr(request.app.state, "sync_now", None)
    if trigger is not None:
        trigger.set()
    return _back(Signal.OK, path="/system")


@router.post("/backup", dependencies=[Depends(require_csrf)])
async def backup(runtime: Runtime = Depends(get_runtime)) -> Response:
    now = runtime.clock.now()
    try:
        path = await backup_database(runtime.db.path, runtime.settings.backup_dir, now)
    except BackupError:
        logger.exception("backup.check_failed")
        return _back(error=SignalError(Signal.BACKUP_FAILED), path="/system")
    async with runtime.db.writer() as session, session.begin():
        await EventRepo(session).record(now, EventKind.BACKUP, file=path.name)
    return _back(Signal.OK, path="/system")


def create_admin_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Lab master admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.state.sync_now = None
    app.add_middleware(ProctorOnly, runtime=runtime)
    app.add_middleware(SecurityHeaders)
    app.add_middleware(HttpMetrics, listener="admin")  # outermost: times refusals too
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.include_router(public)
    app.include_router(router)
    zone = runtime.settings.zone

    def local(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
        """Times are kept in UTC; the proctor reads them in the lab's own zone."""
        return value.astimezone(zone).strftime(fmt) if value is not None else ""

    templates.env.filters["local"] = local
    templates.env.globals["timezone_name"] = runtime.settings.TIMEZONE

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"signal": Signal.OK.value}

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc: LoginRequired) -> Response:
        target = "/login?" + urlencode({"next": exc.next_path})
        if request.headers.get("HX-Request"):  # a live panel: send the whole page to sign-in
            return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"HX-Redirect": target})
        return RedirectResponse(target, status.HTTP_303_SEE_OTHER)

    @app.exception_handler(SignalError)
    async def _signal(request: Request, exc: SignalError) -> Response:
        return _back(error=exc)

    return app


__all__ = ["MESSAGES", "create_admin_app"]
