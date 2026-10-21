"""Exam recipes: draft, check against the bank, approve (approved recipes never change)."""

import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from exam_core.recipe import PoolError, PoolIssue, Recipe, build_pool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.banks import public_question
from distributor.enums import AuditAction, RecipeStatus
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, QuestionRepo, RecipeRepo, end_read
from distributor.settings import Settings
from distributor.signals import Signal, SignalError


@dataclass
class RecipeCheck:
    available: list[int]  # matching questions per rule (before sharing between rules)
    targets: list[int]  # pool size wanted per rule
    errors: list[PoolIssue] = field(default_factory=list)
    warnings: list[PoolIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


class RecipeController:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def check(self, subject: t.Subject, recipe: Recipe) -> RecipeCheck:
        """A dry run of the pool builder against the current bank."""
        rows = await QuestionRepo(self.session).current_bank(subject.id)
        await end_read(self.session)
        bank = [public_question(r) for r in rows]
        factor = self.settings.POOL_FACTOR
        result = RecipeCheck(
            available=[sum(rule.matches(q) for q in bank) for rule in recipe.rules],
            targets=[math.ceil(rule.count * factor) for rule in recipe.rules],
        )
        try:
            plan = build_pool(recipe, bank, pool_factor=factor, rng=random.SystemRandom())
            result.warnings = plan.issues
        except PoolError as exc:
            result.errors = exc.issues
        return result

    async def save(
        self,
        subject: t.Subject,
        user: t.User,
        name: str,
        recipe: Recipe,
        recipe_id: uuid.UUID | None = None,
    ) -> t.Recipe:
        name = name.strip()
        if not name or len(name) > 200:
            raise SignalError(Signal.RECIPE_INVALID, "the name must be 1-200 characters")
        try:
            async with self.session.begin():
                repo = RecipeRepo(self.session)
                if recipe_id is None:
                    row = await repo.create(
                        subject_id=subject.id,
                        name=name,
                        rules=recipe.model_dump(mode="json"),
                        created_by=user.id,
                    )
                else:
                    row = await repo.get_for_subject(recipe_id, subject.id, lock=True)
                    if row is None:
                        raise SignalError(Signal.NOT_FOUND)
                    if row.status is RecipeStatus.APPROVED:
                        raise SignalError(Signal.RECIPE_LOCKED)
                    row.name = name
                    row.rules = recipe.model_dump(mode="json")
                await self.session.flush()
                await AuditRepo(self.session).record(
                    user.username, AuditAction.RECIPE_SAVED, subject=subject.code, recipe=name
                )
        except IntegrityError as exc:
            raise SignalError(Signal.RECIPE_NAME_TAKEN) from exc
        return row

    async def get(self, subject: t.Subject, recipe_id: uuid.UUID) -> t.Recipe:
        row = await RecipeRepo(self.session).get_for_subject(recipe_id, subject.id)
        await end_read(self.session)
        if row is None:
            raise SignalError(Signal.NOT_FOUND)
        return row

    async def list(self, subject: t.Subject) -> list[t.Recipe]:
        rows = await RecipeRepo(self.session).list_for_subject(subject.id)
        await end_read(self.session)
        return rows

    async def approve(self, subject: t.Subject, recipe_id: uuid.UUID, user: t.User) -> RecipeCheck:
        row = await self.get(subject, recipe_id)
        recipe = Recipe.model_validate(row.rules)
        result = await self.check(subject, recipe)
        if not result.ok:
            raise SignalError(Signal.RECIPE_TOO_THIN)
        async with self.session.begin():
            locked = await RecipeRepo(self.session).get_for_subject(
                recipe_id, subject.id, lock=True
            )
            if locked is None:
                raise SignalError(Signal.NOT_FOUND)
            if locked.rules != row.rules:  # edited between check and approve
                raise SignalError(Signal.RECIPE_INVALID, "the recipe changed; check it again")
            if locked.status is not RecipeStatus.APPROVED:
                locked.status = RecipeStatus.APPROVED
                locked.approved_at = datetime.now(UTC)
                await AuditRepo(self.session).record(
                    user.username,
                    AuditAction.RECIPE_APPROVED,
                    subject=subject.code,
                    recipe=row.name,
                )
        return result
