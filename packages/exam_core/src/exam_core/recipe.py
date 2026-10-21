"""Exam recipes and the per-lab pool builder.

A recipe says how one student's exam is made ("4 MCQ from chapter 2, 2 true/false from
chapter 3, 1 easy word bank"). Each lab gets a pool larger than the exam, drawn by the
recipe, and the master draws each student's exam from it with the same recipe.

Pool entries are tagged with the rule they serve, and a question serves at most one rule,
so a student never sees the same question twice even when rules overlap.
"""

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from pydantic import Field

from exam_core.enums import Difficulty, QuestionType
from exam_core.questions.base import MAX_CHAPTER, MIN_CHAPTER, QuestionBase, Strict
from exam_core.questions.registry import PublicQuestion

RECIPE_FORMAT_VERSION = 1
MAX_RULES = 30
MAX_PER_RULE = 50


class RecipeRule(Strict):
    type: QuestionType
    chapter: int | None = Field(None, ge=MIN_CHAPTER, le=MAX_CHAPTER)
    difficulty: Difficulty | None = None
    count: int = Field(ge=1, le=MAX_PER_RULE)

    def matches(self, question: QuestionBase) -> bool:
        return (
            question.type is self.type
            and (self.chapter is None or question.chapter == self.chapter)
            and (self.difficulty is None or question.difficulty is self.difficulty)
        )

    @property
    def specificity(self) -> int:
        return (self.chapter is not None) + (self.difficulty is not None)

    def describe(self) -> str:
        parts = [f"{self.count} x {self.type.value}"]
        if self.chapter is not None:
            parts.append(f"chapter {self.chapter}")
        if self.difficulty is not None:
            parts.append(self.difficulty.value)
        return ", ".join(parts)


class Recipe(Strict):
    format_version: Literal[1] = RECIPE_FORMAT_VERSION
    rules: tuple[RecipeRule, ...] = Field(min_length=1, max_length=MAX_RULES)

    @property
    def total_questions(self) -> int:
        return sum(r.count for r in self.rules)


class PoolEntry(Strict):
    rule_index: int = Field(ge=0)
    question: PublicQuestion


class PoolIssueCode(StrEnum):
    NOT_ENOUGH_QUESTIONS = "not_enough_questions"  # error: not even one exam can be built
    THIN_POOL = "thin_pool"  # warning: pool smaller than count x factor
    SAME_QUESTIONS_EVERY_LAB = "same_questions_every_lab"  # warning: every candidate is used


@dataclass(frozen=True)
class PoolIssue:
    rule_index: int
    code: PoolIssueCode
    available: int
    needed: int
    message: str


@dataclass
class PoolPlan:
    entries: list[PoolEntry] = field(default_factory=list)
    issues: list[PoolIssue] = field(default_factory=list)

    @property
    def question_ids(self) -> set[str]:
        return {e.question.id for e in self.entries}


class PoolError(ValueError):
    def __init__(self, issues: list[PoolIssue]) -> None:
        super().__init__("; ".join(i.message for i in issues))
        self.issues = issues


def build_pool(
    recipe: Recipe,
    questions: Sequence[QuestionBase],
    *,
    pool_factor: float,
    rng: random.Random,
) -> PoolPlan:
    """Pick a pool for one lab. Raises PoolError if any rule cannot fill even one exam.

    Use `random.SystemRandom()` for real packages; a seeded `Random` only in tests.
    """
    if pool_factor < 1:
        raise ValueError("pool_factor must be at least 1")
    candidates = [[q for q in questions if rule.matches(q)] for rule in recipe.rules]
    errors = [
        _not_enough(i, rule, len(candidates[i]))
        for i, rule in enumerate(recipe.rules)
        if len(candidates[i]) < rule.count
    ]
    if errors:
        raise PoolError(errors)

    # Most constrained rules first, so a broad rule doesn't take what a narrow one needs.
    order = sorted(
        range(len(recipe.rules)),
        key=lambda i: (len(candidates[i]), -recipe.rules[i].specificity, i),
    )
    plan = PoolPlan()
    used: set[str] = set()
    chosen: dict[int, list[QuestionBase]] = {}
    for i in order:
        rule = recipe.rules[i]
        available = [q for q in candidates[i] if q.id not in used]
        if len(available) < rule.count:
            errors.append(_not_enough(i, rule, len(available), shared=True))
            continue
        target = math.ceil(rule.count * pool_factor)
        picked = rng.sample(available, min(target, len(available)))
        if len(available) < target:
            plan.issues.append(
                PoolIssue(
                    i,
                    PoolIssueCode.THIN_POOL,
                    len(available),
                    target,
                    f"rule {i + 1} ({rule.describe()}): {len(available)} questions for a pool "
                    f"of {target}; students in a lab will often get the same ones",
                )
            )
        if len(picked) == len(available):
            plan.issues.append(
                PoolIssue(
                    i,
                    PoolIssueCode.SAME_QUESTIONS_EVERY_LAB,
                    len(available),
                    target,
                    f"rule {i + 1} ({rule.describe()}): every matching question is used, "
                    "so every lab gets the same ones; add questions to the bank",
                )
            )
        used.update(q.id for q in picked)
        chosen[i] = picked
    if errors:
        raise PoolError(errors)

    for i in range(len(recipe.rules)):
        plan.entries.extend(PoolEntry(rule_index=i, question=q) for q in chosen[i])
    return plan


def _not_enough(index: int, rule: RecipeRule, available: int, shared: bool = False) -> PoolIssue:
    why = " after other rules took their share" if shared else ""
    return PoolIssue(
        index,
        PoolIssueCode.NOT_ENOUGH_QUESTIONS,
        available,
        rule.count,
        f"rule {index + 1} ({rule.describe()}): needs {rule.count} questions, "
        f"only {available} available{why}",
    )


def pool_overlap(a: PoolPlan, b: PoolPlan) -> float:
    """Share of A's questions that also appear in B (0 = disjoint, 1 = identical)."""
    ids_a, ids_b = a.question_ids, b.question_ids
    return len(ids_a & ids_b) / len(ids_a) if ids_a else 0.0
