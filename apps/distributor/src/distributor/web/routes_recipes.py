"""Recipes: a form of rules, a live check against the bank (HTMX), approval."""

import uuid
from dataclasses import dataclass
from typing import Any

from exam_core.enums import Difficulty, QuestionType
from exam_core.recipe import MAX_RULES, Recipe, RecipeRule
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.auth import SignedIn
from distributor.controllers.recipes import RecipeController
from distributor.enums import RecipeStatus
from distributor.models import tables as t
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web.deps import (
    current_user,
    get_session,
    get_settings,
    owned_subject,
    require_csrf,
)
from distributor.web.templating import templates

router = APIRouter(tags=["Recipes"])

FORM_ROWS = 8
ANY = ""


@dataclass
class RuleRow:
    type: str = ""
    chapter: str = ANY
    difficulty: str = ANY
    count: str = ""
    error: str = ""


def _rows_from_recipe(recipe: Recipe | None) -> list[RuleRow]:
    rows = [
        RuleRow(
            r.type.value,
            str(r.chapter) if r.chapter is not None else ANY,
            r.difficulty.value if r.difficulty else ANY,
            str(r.count),
        )
        for r in (recipe.rules if recipe else ())
    ]
    return rows + [RuleRow() for _ in range(max(0, FORM_ROWS - len(rows)))]


async def _read_form(request: Request) -> tuple[str, list[RuleRow], Recipe | None]:
    """Turn the form into a Recipe, or rows with an error on each bad one."""
    form = await request.form()
    name = str(form.get("name", "")).strip()
    columns = [form.getlist(f"rule_{k}") for k in ("type", "chapter", "difficulty", "count")]
    rows = [RuleRow(*map(str, values)) for values in zip(*columns, strict=False)][:MAX_RULES]
    rules: list[RecipeRule] = []
    for row in rows:
        if not row.type and not row.count:
            continue  # an empty row
        try:
            rules.append(
                RecipeRule(
                    type=QuestionType(row.type),
                    chapter=int(row.chapter) if row.chapter else None,
                    difficulty=Difficulty(row.difficulty) if row.difficulty else None,
                    count=int(row.count),
                )
            )
        except (ValueError, ValidationError):
            row.error = "Choose a type and a count from 1 to 50."
    if any(r.error for r in rows) or not rules:
        if not rules and rows:
            rows[0].error = rows[0].error or "Add at least one rule."
        return name, rows + [RuleRow() for _ in range(max(0, FORM_ROWS - len(rows)))], None
    return name, rows, Recipe(rules=tuple(rules))


def _context(subject: t.Subject, user: Any, **extra: Any) -> dict[str, Any]:
    return {
        "subject": subject,
        "user": user,
        "types": list(QuestionType),
        "difficulties": list(Difficulty),
        **extra,
    }


@router.get("/subjects/{code}/recipes/new")
async def new_recipe(
    request: Request,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(current_user),
) -> Response:
    return templates.TemplateResponse(
        request, "recipe.html", _context(subject, signed_in.user, rows=_rows_from_recipe(None))
    )


@router.post("/subjects/{code}/recipes")
async def save_recipe(
    request: Request,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    form = await request.form()
    recipe_id = uuid.UUID(str(form["recipe_id"])) if form.get("recipe_id") else None
    name, rows, recipe = await _read_form(request)
    ctx = _context(subject, signed_in.user, rows=rows, name=name, recipe_id=recipe_id)
    if recipe is None:
        return templates.TemplateResponse(
            request,
            "recipe.html",
            {**ctx, "signal": Signal.RECIPE_INVALID},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    try:
        saved = await RecipeController(session, settings).save(
            subject, signed_in.user, name, recipe, recipe_id
        )
    except SignalError as exc:
        if exc.signal is Signal.NOT_FOUND:
            raise
        return templates.TemplateResponse(
            request,
            "recipe.html",
            {**ctx, "signal": exc.signal},
            status_code=status.HTTP_409_CONFLICT,
        )
    return RedirectResponse(
        f"/subjects/{subject.code}/recipes/{saved.id}?done={Signal.RECIPE_SAVED.value}",
        status.HTTP_303_SEE_OTHER,
    )


@router.get("/subjects/{code}/recipes/{recipe_id}")
async def show_recipe(
    request: Request,
    recipe_id: uuid.UUID,
    done: Signal | None = None,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    controller = RecipeController(session, settings)
    row = await controller.get(subject, recipe_id)
    recipe = Recipe.model_validate(row.rules)
    return templates.TemplateResponse(
        request,
        "recipe.html",
        _context(
            subject,
            signed_in.user,
            rows=_rows_from_recipe(recipe),
            name=row.name,
            recipe_id=row.id,
            locked=row.status is RecipeStatus.APPROVED,
            check=await controller.check(subject, recipe),
            recipe=recipe,
            done=done,
        ),
    )


@router.post("/subjects/{code}/recipes/check")
async def check_recipe(
    request: Request,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """HTMX: re-check the rules as typed, without saving."""
    _, _rows, recipe = await _read_form(request)
    check = await RecipeController(session, settings).check(subject, recipe) if recipe else None
    return templates.TemplateResponse(
        request,
        "partials/recipe_check.html",
        {"check": check, "recipe": recipe, "invalid": recipe is None},
    )


@router.post("/subjects/{code}/recipes/{recipe_id}/approve")
async def approve_recipe(
    request: Request,
    recipe_id: uuid.UUID,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    await RecipeController(session, settings).approve(subject, recipe_id, signed_in.user)
    return RedirectResponse(
        f"/subjects/{subject.code}/recipes/{recipe_id}?done={Signal.RECIPE_APPROVED.value}",
        status.HTTP_303_SEE_OTHER,
    )
