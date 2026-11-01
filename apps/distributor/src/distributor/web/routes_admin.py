"""The coordinator's web console (role: admin). Same network, session, CSRF and audit rules as
the doctors' pages; a doctor asking for any of these pages gets 404."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from exam_core.calendar import CalendarItem, build_week, week_start
from exam_core.keys import PublicKeyBundle
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.admin import AdminController, AdminError
from distributor.controllers.auth import SignedIn
from distributor.controllers.exams import ExamController, ExamError, RosterChoice
from distributor.controllers.labs import LabController, LabError, RemoveOutcome
from distributor.controllers.lifecycle import ExamLifecycle
from distributor.controllers.retention import (
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    RetentionController,
)
from distributor.controllers.roster_template import build_roster_template
from distributor.enums import ExamStatus, UserRole
from distributor.keys import KeyFileError, load_distributor_keys
from distributor.security import Passwords
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web.deps import (
    current_user,
    ensure_recent_password,
    get_passwords,
    get_session,
    get_settings,
    require_csrf,
)
from distributor.web.routes_subjects import read_limited
from distributor.web.templating import templates

router = APIRouter(prefix="/admin", tags=["Admin"])

PUBLIC_KEY_MAX_BYTES = 4096
EXPECTED = (AdminError, ExamError, LabError, KeyFileError, ValueError)

DONE = {
    "password_confirmed": "Password confirmed. Press the button again to continue.",
    "user_created": "Account created. Give the person their username and first password.",
    "proctor_created": "Proctor created. Give them their username (not their name) and first "
    "password. Each of their labs receives the account within about a minute, or after the "
    "wave if one is running.",
    "user_updated": "Account updated.",
    "password_reset": "Password reset. The person was signed out everywhere.",
    "subject_created": "Subject created.",
    "owners_updated": "Subject owners updated.",
    "lab_saved": "Lab saved.",
    "lab_enrolled": "Lab enrolled: its master can now sync.",
    "lab_already": "These keys were already enrolled for this lab.",
    "lab_revoked": "Enrollment revoked. Also revoke the lab's TLS certificate with exam-tools.",
    "plan_checked": "Plan checked. Nothing is created until you press Create and build.",
    "plan_applied": "Done. Review each exam, then publish it from its page.",
    "lab_deleted": "Lab removed. It had no exams, so nothing else changed.",
    "lab_retired": "Lab removed. Past exams and results keep it; its master can no longer sync.",
    "lab_restored": "Lab restored. Enroll its master again before using it in an exam.",
    "exam_created": "Exam created. Import a roster for each lab next.",
    "roster_imported": "Roster imported. Build the packages again before publishing.",
    "published": "Packages published: masters pick them up on their next sync.",
    "exam_deleted": "Exam deleted, with its labs, rosters, wave codes and packages.",
    "exam_cancelled": (
        "Exam cancelled: lab masters can no longer download it. Results that still arrive are kept."
    ),
    "exam_archived": (
        "Exam archived: hidden from the lists and read-only. Its results stay available."
    ),
    "exam_unarchived": "Exam restored from the archive.",
    "rerun_created": "Re-run created: check its roster and window, then build and publish it.",
    "avoid_updated": "Saved. Build the packages again.",
    "lab_added": "Lab added. Import its roster, then build the packages again.",
    "lab_removed": "Lab removed, with its roster and wave codes. Build the packages again.",
    "exam_purged": "Exam and its results permanently removed. One audit line records it.",
    "retention_saved": "Retention settings saved.",
}


async def admin(signed_in: SignedIn = Depends(current_user)) -> SignedIn:
    if signed_in.user.role is not UserRole.ADMIN:
        raise SignalError(Signal.NOT_FOUND)  # the console does not exist for doctors
    return signed_in


async def admin_write(signed_in: SignedIn = Depends(require_csrf)) -> SignedIn:
    return await admin(signed_in)


async def admin_confirmed(
    request: Request,
    signed_in: SignedIn = Depends(admin_write),
    settings: Settings = Depends(get_settings),
) -> SignedIn:
    """Sensitive actions: the coordinator re-entered their password in the last few minutes.
    Checked after the admin check, so doctors still get "not found", never a password prompt."""
    ensure_recent_password(request, signed_in, settings, "/admin")
    return signed_in


def controller(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    passwords: Passwords = Depends(get_passwords),
) -> AdminController:
    return AdminController(session, settings, passwords)


def _error_text(exc: Exception) -> str:
    if isinstance(exc, ExamError):
        return "; ".join(exc.problems)
    if isinstance(exc, ValidationError):
        return "the input is not valid: " + "; ".join(e["msg"] for e in exc.errors())
    return str(exc)


def _done(path: str, code: str) -> Response:
    return RedirectResponse(f"{path}?done={code}", status.HTTP_303_SEE_OTHER)


async def _page(
    request: Request,
    template: str,
    signed_in: SignedIn,
    tab: str,
    build: Callable[[], Awaitable[dict[str, Any]]],
    *,
    error: str | None = None,
    extra: dict[str, Any] | None = None,
) -> Response:
    done = request.query_params.get("done")
    context = {
        "user": signed_in.user,
        "section": "admin",
        "tab": tab,
        "done": DONE.get(done or ""),
        "error": error,
        **(await build()),
        **(extra or {}),
    }
    code = status.HTTP_400_BAD_REQUEST if error else status.HTTP_200_OK
    return templates.TemplateResponse(request, template, context, status_code=code)


# ---- overview -------------------------------------------------------------------------------


@router.get("")
async def overview(
    request: Request, signed_in: SignedIn = Depends(admin), c: AdminController = Depends(controller)
) -> Response:
    async def build() -> dict[str, Any]:
        return {"overview": await c.overview()}

    return await _page(request, "admin/overview.html", signed_in, "overview", build)


# ---- people -----------------------------------------------------------------------------------


@router.get("/users")
async def users(
    request: Request, signed_in: SignedIn = Depends(admin), c: AdminController = Depends(controller)
) -> Response:
    return await _page(request, "admin/users.html", signed_in, "users", _users_ctx(c))


def _users_ctx(c: AdminController) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        labs = [lab for lab, _ in await c.labs() if lab.removed_at is None]
        return {"users": await c.users(), "roles": list(UserRole), "labs": labs}

    return build


@router.post("/users")
async def create_user(
    request: Request,
    username: str = Form(max_length=64),
    display_name: str = Form(max_length=200),
    role: UserRole = Form(...),
    password: str = Form(max_length=256),
    labs: list[str] = Form(default=[]),
    signed_in: SignedIn = Depends(admin_write),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await c.create_user(signed_in.user.username, username, display_name, role, password, labs)
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/users.html",
            signed_in,
            "users",
            _users_ctx(c),
            error=_error_text(exc),
            extra={"form": {"username": username, "display_name": display_name}},
        )
    return _done("/admin/users", "proctor_created" if role is UserRole.PROCTOR else "user_created")


@router.post("/users/{user_id}/labs")
async def set_proctor_labs(
    request: Request,
    user_id: uuid.UUID,
    labs: list[str] = Form(default=[]),
    signed_in: SignedIn = Depends(admin_confirmed),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await c.set_proctor_labs(signed_in.user.username, user_id, labs)
    except EXPECTED as exc:
        return await _page(
            request, "admin/users.html", signed_in, "users", _users_ctx(c), error=_error_text(exc)
        )
    return _done("/admin/users", "user_updated")


@router.post("/users/{user_id}/active")
async def set_active(
    request: Request,
    user_id: uuid.UUID,
    active: bool = Form(...),
    signed_in: SignedIn = Depends(admin_confirmed),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await c.set_active(signed_in.user.id, signed_in.user.username, user_id, active)
    except EXPECTED as exc:
        return await _page(
            request, "admin/users.html", signed_in, "users", _users_ctx(c), error=_error_text(exc)
        )
    return _done("/admin/users", "user_updated")


@router.post("/users/{user_id}/password")
async def reset_password(
    request: Request,
    user_id: uuid.UUID,
    password: str = Form(max_length=256),
    signed_in: SignedIn = Depends(admin_confirmed),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await c.reset_password(signed_in.user.username, user_id, password)
    except EXPECTED as exc:
        return await _page(
            request, "admin/users.html", signed_in, "users", _users_ctx(c), error=_error_text(exc)
        )
    return _done("/admin/users", "password_reset")


# ---- subjects ---------------------------------------------------------------------------------


def _subjects_ctx(c: AdminController) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        users = await c.users()
        return {
            "subjects": await c.subjects(),
            "doctors": [u for u, _, _ in users if u.role is UserRole.DOCTOR and u.is_active],
        }

    return build


@router.get("/subjects")
async def subjects(
    request: Request, signed_in: SignedIn = Depends(admin), c: AdminController = Depends(controller)
) -> Response:
    return await _page(request, "admin/subjects.html", signed_in, "subjects", _subjects_ctx(c))


@router.post("/subjects")
async def create_subject(
    request: Request,
    code: str = Form(max_length=32),
    title: str = Form(max_length=200),
    chapters: str = Form(max_length=200),
    signed_in: SignedIn = Depends(admin_write),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await c.create_subject(signed_in.user.username, code, title, chapters)
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/subjects.html",
            signed_in,
            "subjects",
            _subjects_ctx(c),
            error=_error_text(exc),
            extra={"form": {"code": code, "title": title, "chapters": chapters}},
        )
    return _done("/admin/subjects", "subject_created")


@router.post("/subjects/{code}/owners")
async def subject_owner(
    request: Request,
    code: str,
    username: str = Form(max_length=64),
    action: str = Form(pattern="^(add|remove)$"),
    signed_in: SignedIn = Depends(admin_confirmed),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await c.set_owner(signed_in.user.username, code, username, action == "add")
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/subjects.html",
            signed_in,
            "subjects",
            _subjects_ctx(c),
            error=_error_text(exc),
        )
    return _done("/admin/subjects", "owners_updated")


# ---- labs -------------------------------------------------------------------------------------


def _labs_ctx(session: AsyncSession) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        rows = await LabController(session).list()
        return {"labs": rows}

    return build


@router.get("/labs")
async def labs(
    request: Request,
    signed_in: SignedIn = Depends(admin),
    session: AsyncSession = Depends(get_session),
) -> Response:
    return await _page(request, "admin/labs.html", signed_in, "labs", _labs_ctx(session))


@router.post("/labs")
async def save_lab(
    request: Request,
    lab_id: str = Form(max_length=32),
    name: str = Form("", max_length=200),
    location: str = Form("", max_length=200),
    seats: int = Form(ge=1, le=500),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
) -> Response:
    try:
        await LabController(session).save_lab(
            lab_id.strip(), name, seats, signed_in.user.username, location=location
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/labs.html",
            signed_in,
            "labs",
            _labs_ctx(session),
            error=_error_text(exc),
        )
    return _done("/admin/labs", "lab_saved")


@router.post("/labs/{lab_id}/enroll")
async def enroll_lab(
    request: Request,
    lab_id: str,
    bundle: UploadFile = File(...),
    signing_fingerprint: str = Form(max_length=120),
    encryption_fingerprint: str = Form(max_length=120),
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    try:
        data = await read_limited(bundle, PUBLIC_KEY_MAX_BYTES)
        public = PublicKeyBundle.model_validate_json(data)
        if public.owner_id != lab_id:
            raise LabError(f"this public.json belongs to {public.owner_id}, not {lab_id}")
        added = await LabController(session).enroll(
            public, signing_fingerprint, encryption_fingerprint, signed_in.user.username
        )
    except (*EXPECTED, ValidationError, SignalError) as exc:
        message = (
            "the file is too large to be a public.json"
            if isinstance(exc, SignalError)
            else _error_text(exc)
        )
        return await _page(
            request, "admin/labs.html", signed_in, "labs", _labs_ctx(session), error=message
        )
    return _done("/admin/labs", "lab_enrolled" if added else "lab_already")


@router.post("/labs/{lab_id}/revoke")
async def revoke_lab(
    lab_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await LabController(session).revoke(lab_id, signed_in.user.username)
    return _done("/admin/labs", "lab_revoked")


@router.post("/labs/{lab_id}/remove")
async def remove_lab_everywhere(
    request: Request,
    lab_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
) -> Response:
    try:
        outcome = await LabController(session).remove(lab_id, signed_in.user.username)
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/labs.html",
            signed_in,
            "labs",
            _labs_ctx(session),
            error=_error_text(exc),
        )
    deleted = outcome is RemoveOutcome.DELETED
    return _done("/admin/labs", "lab_deleted" if deleted else "lab_retired")


@router.post("/labs/{lab_id}/restore")
async def restore_lab(
    lab_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await LabController(session).restore(lab_id, signed_in.user.username)
    return _done("/admin/labs", "lab_restored")


# ---- exams ------------------------------------------------------------------------------------


def _exams_ctx(
    c: AdminController, archived: bool = False
) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        return {
            "exams": await c.exams(archived=archived),
            "archived": archived,
            **(await c.exam_form_choices()),
        }

    return build


@router.get("/exams")
async def exams(
    request: Request,
    archived: bool = Query(False),
    signed_in: SignedIn = Depends(admin),
    c: AdminController = Depends(controller),
) -> Response:
    return await _page(request, "admin/exams.html", signed_in, "exams", _exams_ctx(c, archived))


def _calendar_ctx(
    c: AdminController, settings: Settings, week: date | None, lab: str | None
) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        now = datetime.now(UTC)
        zone = settings.zone
        first = week_start(week or now.astimezone(zone).date())
        since = datetime.combine(first - timedelta(days=1), time(), zone)  # waves past midnight
        waves, labs = await c.calendar(since, since + timedelta(days=9))
        tones = {lab_id: n for n, lab_id in enumerate(labs)}
        items = []
        for wave, exam, received in waves:
            if lab and wave.lab_id != lab:
                continue
            start = wave.scheduled_start or exam.valid_from
            end = start + timedelta(seconds=exam.duration_seconds)
            if exam.status is ExamStatus.DRAFT:
                state = "draft"
            elif received:
                state = "done"
            else:
                state = "live" if wave.scheduled_start and start <= now < end else "planned"
            items.append(
                CalendarItem(
                    key=f"{exam.id}:{wave.lab_id}:{wave.number}",
                    start=start,
                    end=end,
                    title=exam.title,
                    detail=f"{wave.lab_id} · wave {wave.number}",
                    href=f"/admin/exams/{exam.id}",
                    tone=tones.get(wave.lab_id, len(tones)),
                    state=state,
                    timed=wave.scheduled_start is not None,
                )
            )
        return {
            "week": build_week(items, anchor=first, zone=zone, now=now),
            "labs": [(lab_id, tones[lab_id]) for lab_id in labs],
            "lab": lab if lab in tones else None,
        }

    return build


@router.get("/calendar")
async def calendar(
    request: Request,
    week: date | None = None,
    lab: str | None = Query(None, max_length=32),
    signed_in: SignedIn = Depends(admin),
    c: AdminController = Depends(controller),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Every lab's waves on a week calendar."""
    return await _page(
        request, "admin/calendar.html", signed_in, "calendar", _calendar_ctx(c, settings, week, lab)
    )


def _local(value: str, settings: Settings) -> datetime:
    """A datetime-local form value, read in the institute's time zone."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AdminError("dates must look like 2026-11-01T08:00") from exc
    return parsed.replace(tzinfo=settings.zone)


@router.post("/exams")
async def create_exam(
    request: Request,
    exam_id: str = Form(max_length=64),
    recipe_pick: str = Form(max_length=240),
    title: str = Form(max_length=200),
    minutes: int = Form(ge=1, le=240),
    valid_from: str = Form(max_length=32),
    valid_until: str = Form(max_length=32),
    labs: list[str] = Form([]),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    form = {
        "exam_id": exam_id,
        "recipe_pick": recipe_pick,
        "title": title,
        "minutes": minutes,
        "valid_from": valid_from,
        "valid_until": valid_until,
        "labs": labs,
    }
    subject, _, recipe = recipe_pick.partition("::")
    try:
        await ExamController(session, settings).create(
            exam_id=exam_id.strip(),
            subject_code=subject,
            recipe_name=recipe,
            title=title.strip(),
            duration_seconds=minutes * 60,
            valid_from=_local(valid_from, settings),
            valid_until=_local(valid_until, settings),
            lab_ids=labs,
            actor=signed_in.user.username,
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exams.html",
            signed_in,
            "exams",
            _exams_ctx(c),
            error=_error_text(exc),
            extra={"form": form},
        )
    return _done(f"/admin/exams/{exam_id.strip()}", "exam_created")


def _exam_ctx(c: AdminController, exam_id: str) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        try:
            return await c.exam_detail(exam_id)
        except AdminError as exc:
            raise SignalError(Signal.NOT_FOUND) from exc

    return build


@router.get("/exams/{exam_id}")
async def exam_detail(
    request: Request,
    exam_id: str,
    signed_in: SignedIn = Depends(admin),
    c: AdminController = Depends(controller),
) -> Response:
    return await _page(request, "admin/exam.html", signed_in, "exams", _exam_ctx(c, exam_id))


@router.get("/roster-template.xlsx")
async def roster_template(signed_in: SignedIn = Depends(admin)) -> Response:
    return Response(
        build_roster_template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="roster-template.xlsx"'},
    )


@router.post("/exams/{exam_id}/roster")
async def import_roster(
    request: Request,
    exam_id: str,
    lab_id: str = Form(max_length=32),
    roster: UploadFile = File(...),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        data = await read_limited(roster, settings.IMPORT_XLSX_MAX_BYTES)
        await ExamController(session, settings).import_roster(
            exam_id, lab_id, data, signed_in.user.username
        )
    except (*EXPECTED, SignalError) as exc:
        message = (
            "the roster file is too large" if isinstance(exc, SignalError) else _error_text(exc)
        )
        return await _page(
            request, "admin/exam.html", signed_in, "exams", _exam_ctx(c, exam_id), error=message
        )
    return _done(f"/admin/exams/{exam_id}", "roster_imported")


@router.post("/exams/{exam_id}/rerun")
async def rerun_exam(
    request: Request,
    exam_id: str,
    new_id: str = Form(max_length=64, alias="exam_id"),
    title: str = Form("", max_length=200),
    valid_from: str = Form(max_length=32),
    valid_until: str = Form(max_length=32),
    roster: RosterChoice = Form(),
    avoid_previous: str = Form(""),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await ExamController(session, settings).create_rerun(
            exam_id,
            exam_id=new_id.strip(),
            title=title,
            valid_from=_local(valid_from, settings),
            valid_until=_local(valid_until, settings),
            roster=roster,
            avoid_previous=avoid_previous == "yes",
            actor=signed_in.user.username,
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exam.html",
            signed_in,
            "exams",
            _exam_ctx(c, exam_id),
            error=_error_text(exc),
            extra={"open_rerun": True},
        )
    return _done(f"/admin/exams/{new_id.strip()}", "rerun_created")


@router.post("/exams/{exam_id}/avoid-previous")
async def set_avoid_previous(
    request: Request,
    exam_id: str,
    avoid: str = Form(""),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await ExamController(session, settings).set_avoid_previous(
            exam_id, avoid == "yes", signed_in.user.username
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exam.html",
            signed_in,
            "exams",
            _exam_ctx(c, exam_id),
            error=_error_text(exc),
        )
    return _done(f"/admin/exams/{exam_id}", "avoid_updated")


@router.post("/exams/{exam_id}/labs")
async def add_exam_lab(
    request: Request,
    exam_id: str,
    lab_id: str = Form(max_length=32),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await ExamController(session, settings).add_lab(exam_id, lab_id, signed_in.user.username)
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exam.html",
            signed_in,
            "exams",
            _exam_ctx(c, exam_id),
            error=_error_text(exc),
        )
    return _done(f"/admin/exams/{exam_id}", "lab_added")


@router.post("/exams/{exam_id}/labs/{lab_id}/remove")
async def remove_exam_lab(
    request: Request,
    exam_id: str,
    lab_id: str,
    confirm: str = Form(""),
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await ExamController(session, settings).remove_lab(
            exam_id, lab_id, signed_in.user.username, confirmed=confirm == "yes"
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exam.html",
            signed_in,
            "exams",
            _exam_ctx(c, exam_id),
            error=_error_text(exc),
        )
    return _done(f"/admin/exams/{exam_id}", "lab_removed")


@router.post("/exams/{exam_id}/build")
async def build_packages(
    request: Request,
    exam_id: str,
    signed_in: SignedIn = Depends(admin_write),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        keys = load_distributor_keys(settings.DISTRIBUTOR_KEYS_PATH)
        report = await ExamController(session, settings).build_packages(
            exam_id, keys, signed_in.user.username
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exam.html",
            signed_in,
            "exams",
            _exam_ctx(c, exam_id),
            error=_error_text(exc),
        )
    return await _page(
        request,
        "admin/exam.html",
        signed_in,
        "exams",
        _exam_ctx(c, exam_id),
        extra={"report": report},
    )


@router.post("/exams/{exam_id}/publish")
async def publish(
    request: Request,
    exam_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await ExamController(session, settings).publish(exam_id, signed_in.user.username)
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/exam.html",
            signed_in,
            "exams",
            _exam_ctx(c, exam_id),
            error=_error_text(exc),
        )
    return _done(f"/admin/exams/{exam_id}", "published")


def _confirmed_by_checkbox(confirm: str) -> None:
    """Deleting and cancelling need the "I understand" box ticked (checked here, not just in the
    browser: it works without scripts and can't be skipped)."""
    if confirm != "yes":
        raise AdminError("tick the box to confirm you understand what this removes")


@router.post("/exams/{exam_id}/delete")
async def delete_exam(
    request: Request,
    exam_id: str,
    confirm: str = Form(""),
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        _confirmed_by_checkbox(confirm)
        await ExamLifecycle(session).delete(exam_id, signed_in.user.username)
    except EXPECTED as exc:
        return await _page(
            request, "admin/exam.html", signed_in, "exams", _exam_ctx(c, exam_id), error=str(exc)
        )
    return _done("/admin/exams", "exam_deleted")


@router.post("/exams/{exam_id}/cancel")
async def cancel_exam(
    request: Request,
    exam_id: str,
    confirm: str = Form(""),
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        _confirmed_by_checkbox(confirm)
        await ExamLifecycle(session).cancel(exam_id, signed_in.user.username)
    except EXPECTED as exc:
        return await _page(
            request, "admin/exam.html", signed_in, "exams", _exam_ctx(c, exam_id), error=str(exc)
        )
    return _done(f"/admin/exams/{exam_id}", "exam_cancelled")


@router.post("/exams/{exam_id}/archive")
async def archive_exam(
    request: Request,
    exam_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        await ExamLifecycle(session).archive(exam_id, signed_in.user.username)
    except EXPECTED as exc:
        return await _page(
            request, "admin/exam.html", signed_in, "exams", _exam_ctx(c, exam_id), error=str(exc)
        )
    return _done(f"/admin/exams/{exam_id}", "exam_archived")


@router.post("/exams/{exam_id}/unarchive")
async def unarchive_exam(
    exam_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await ExamLifecycle(session).unarchive(exam_id, signed_in.user.username)
    return _done(f"/admin/exams/{exam_id}", "exam_unarchived")


@router.post("/exams/{exam_id}/purge")
async def purge_exam(
    request: Request,
    exam_id: str,
    confirm: str = Form(""),
    typed_id: str = Form("", max_length=64),
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    c: AdminController = Depends(controller),
) -> Response:
    try:
        _confirmed_by_checkbox(confirm)
        await RetentionController(session).purge(
            exam_id, signed_in.user.username, datetime.now(UTC), typed_id
        )
    except EXPECTED as exc:
        return await _page(
            request, "admin/exam.html", signed_in, "exams", _exam_ctx(c, exam_id), error=str(exc)
        )
    return _done("/admin/exams", "exam_purged")


def _settings_ctx(session: AsyncSession) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        retention = RetentionController(session)
        policy = await retention.policy()
        return {
            "policy": policy,
            "due": await retention.due(datetime.now(UTC)),
            "min_days": MIN_RETENTION_DAYS,
            "max_days": MAX_RETENTION_DAYS,
        }

    return build


@router.get("/settings")
async def settings_page(
    request: Request,
    signed_in: SignedIn = Depends(admin),
    session: AsyncSession = Depends(get_session),
) -> Response:
    return await _page(
        request, "admin/settings.html", signed_in, "settings", _settings_ctx(session)
    )


@router.post("/settings")
async def save_settings(
    request: Request,
    retention_days: str = Form("", max_length=8),
    auto_purge: str = Form(""),
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
) -> Response:
    try:
        days = int(retention_days) if retention_days.strip() else None
    except ValueError:
        days = -1  # refused below with the range in the message
    try:
        await RetentionController(session).set_policy(
            signed_in.user.username, days, auto_purge == "yes"
        )
    except EXPECTED as exc:
        return await _page(
            request,
            "admin/settings.html",
            signed_in,
            "settings",
            _settings_ctx(session),
            error=str(exc),
        )
    return _done("/admin/settings", "retention_saved")


@router.post("/exams/{exam_id}/wave-codes")
async def wave_codes(
    request: Request,
    exam_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    c: AdminController = Depends(controller),
) -> Response:
    """Shown only in answer to a POST (never cached, never in a URL), and audited."""
    codes = await ExamController(session, settings).wave_codes(exam_id, signed_in.user.username)
    return await _page(
        request,
        "admin/exam.html",
        signed_in,
        "exams",
        _exam_ctx(c, exam_id),
        extra={"codes": codes},
    )


@router.post("/exams/{exam_id}/passwords")
async def student_passwords(
    exam_id: str,
    signed_in: SignedIn = Depends(admin_confirmed),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """A download in answer to a POST (never cached, never in a URL), and audited."""
    filename, data = await ExamController(session, settings).student_passwords_csv(
        exam_id, signed_in.user.username
    )
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# ---- audit ------------------------------------------------------------------------------------


@router.get("/audit")
async def audit(
    request: Request,
    before: int | None = Query(None, ge=1),
    signed_in: SignedIn = Depends(admin),
    c: AdminController = Depends(controller),
) -> Response:
    async def build() -> dict[str, Any]:
        rows = await c.audit_page(before, 50)
        return {"entries": rows, "next_before": rows[-1].id if len(rows) == 50 else None}

    return await _page(request, "admin/audit.html", signed_in, "audit", build)
