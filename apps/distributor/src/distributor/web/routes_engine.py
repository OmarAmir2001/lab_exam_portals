"""Admin console -> Exam engine: upload a plan (one row per exam), see the check, create and
build the exams, download who sits where and when. Publishing stays on each exam's page."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.auth import SignedIn
from distributor.controllers.engine import EngineError, ExamEngine, PlanError, build_plan_template
from distributor.controllers.roster_source import RosterSource, roster_source
from distributor.enums import RosterSourceKind
from distributor.keys import KeyFileError, load_distributor_keys
from distributor.settings import Settings
from distributor.signals import SignalError
from distributor.web.deps import get_session, get_settings
from distributor.web.routes_admin import _done, _page, admin, admin_write
from distributor.web.routes_subjects import read_limited

router = APIRouter(prefix="/admin/engine", tags=["Admin"])

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def get_roster_source(settings: Settings = Depends(get_settings)) -> RosterSource | None:
    return roster_source(settings)


def engine(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    source: RosterSource | None = Depends(get_roster_source),
) -> ExamEngine:
    return ExamEngine(session, settings, source)


def _source_view(settings: Settings) -> dict[str, Any]:
    kind = settings.ROSTER_SOURCE
    return {
        "kind": kind.value,
        "url": settings.ROSTER_API_URL if kind is RosterSourceKind.HTTP else None,
        "simulated_size": settings.ROSTER_SIMULATED_STUDENTS,
    }


def _home_ctx(e: ExamEngine, settings: Settings) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        return {"plans": await e.recent(), "source": _source_view(settings)}

    return build


def _plan_ctx(
    e: ExamEngine, settings: Settings, plan_id: uuid.UUID
) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def build() -> dict[str, Any]:
        return {"plan": await e.get(plan_id), "source": _source_view(settings)}

    return build


@router.get("")
async def engine_home(
    request: Request,
    signed_in: SignedIn = Depends(admin),
    e: ExamEngine = Depends(engine),
    settings: Settings = Depends(get_settings),
) -> Response:
    return await _page(request, "admin/engine.html", signed_in, "engine", _home_ctx(e, settings))


@router.get("/template.xlsx")
async def plan_template(signed_in: SignedIn = Depends(admin)) -> Response:
    return Response(
        build_plan_template(),
        media_type=XLSX,
        headers={"Content-Disposition": 'attachment; filename="exam-plan-template.xlsx"'},
    )


@router.post("")
async def upload_plan(
    request: Request,
    plan: UploadFile = File(...),
    signed_in: SignedIn = Depends(admin_write),
    e: ExamEngine = Depends(engine),
    settings: Settings = Depends(get_settings),
) -> Response:
    try:
        data = await read_limited(plan, settings.IMPORT_XLSX_MAX_BYTES)
        plan_id = await e.upload(plan.filename or "plan.xlsx", data, signed_in.user.username)
        await e.check(plan_id)
    except (PlanError, SignalError) as exc:
        problems = exc.problems if isinstance(exc, PlanError) else ["the plan file is too large"]
        return await _page(
            request,
            "admin/engine.html",
            signed_in,
            "engine",
            _home_ctx(e, settings),
            error="The plan was not stored: fix it and upload it again.",
            extra={"plan_problems": problems},
        )
    return _done(f"/admin/engine/{plan_id}", "plan_checked")


@router.get("/{plan_id}")
async def plan_page(
    request: Request,
    plan_id: uuid.UUID,
    signed_in: SignedIn = Depends(admin),
    e: ExamEngine = Depends(engine),
    settings: Settings = Depends(get_settings),
) -> Response:
    return await _page(
        request, "admin/engine_plan.html", signed_in, "engine", _plan_ctx(e, settings, plan_id)
    )


@router.post("/{plan_id}/check")
async def check_plan(
    plan_id: uuid.UUID,
    signed_in: SignedIn = Depends(admin_write),
    e: ExamEngine = Depends(engine),
) -> Response:
    await e.check(plan_id)
    return _done(f"/admin/engine/{plan_id}", "plan_checked")


@router.post("/{plan_id}/apply")
async def apply_plan(
    request: Request,
    plan_id: uuid.UUID,
    signed_in: SignedIn = Depends(admin_write),
    e: ExamEngine = Depends(engine),
    settings: Settings = Depends(get_settings),
) -> Response:
    try:
        keys = load_distributor_keys(settings.DISTRIBUTOR_KEYS_PATH)
        await e.apply(plan_id, keys, signed_in.user.username)
    except (EngineError, KeyFileError, PlanError) as exc:
        return await _page(
            request,
            "admin/engine_plan.html",
            signed_in,
            "engine",
            _plan_ctx(e, settings, plan_id),
            error=str(exc),
        )
    return _done(f"/admin/engine/{plan_id}", "plan_applied")


@router.get("/{plan_id}/schedule.xlsx")
async def schedule(
    plan_id: uuid.UUID,
    signed_in: SignedIn = Depends(admin),
    e: ExamEngine = Depends(engine),
) -> Response:
    filename, data = await e.schedule_xlsx(plan_id)
    return Response(
        data,
        media_type=XLSX,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
