"""Each student's personal paper: a draw from the lab's pool by the recipe, then shuffled.

The seed is random (from `secrets`); the permutation is reproducible from it, so the exact
paper can be rebuilt for a dispute. What the student saw (question ID + version and the
option or word order) is recorded and sent back with the results.
"""

import random
import re
import secrets
from collections.abc import Sequence
from typing import Any

from exam_core.enums import QuestionType
from exam_core.questions.base import ItemId, QuestionId, Strict
from exam_core.questions.registry import PublicQuestion
from exam_core.recipe import PoolEntry, Recipe

SEED_BYTES = 16
_SEED_RE = re.compile(r"^[0-9a-f]{32}$")


class DrawError(ValueError):
    pass


class SeenQuestion(Strict):
    question_id: QuestionId
    version: int
    item_order: tuple[ItemId, ...] = ()  # option IDs (MCQ) or word IDs (word bank) as shown


class Paper(Strict):
    seed: str
    questions: tuple[PublicQuestion, ...]
    seen: tuple[SeenQuestion, ...]


def new_seed() -> str:
    return secrets.token_hex(SEED_BYTES)


def _shuffled_items(question: Any, rng: random.Random) -> tuple[Any, tuple[str, ...]]:
    if question.type is QuestionType.MCQ:
        options = list(question.options)
        rng.shuffle(options)
        return question.model_copy(update={"options": tuple(options)}), tuple(o.id for o in options)
    if question.type is QuestionType.WORD_BANK:
        bank = list(question.bank)
        rng.shuffle(bank)
        return question.model_copy(update={"bank": tuple(bank)}), tuple(w.id for w in bank)
    return question, ()


def draw_paper(entries: Sequence[PoolEntry], recipe: Recipe, seed: str) -> Paper:
    if not _SEED_RE.fullmatch(seed):
        raise ValueError("seed must be 32 lowercase hex characters")
    rng = random.Random(int(seed, 16))  # noqa: S311 - reproducible permutation; the seed is secret
    picked = []
    for index, rule in enumerate(recipe.rules):
        candidates = [e.question for e in entries if e.rule_index == index]
        if len(candidates) < rule.count:
            raise DrawError(
                f"rule {index + 1} needs {rule.count} questions, the pool has {len(candidates)}"
            )
        picked.extend(rng.sample(candidates, rule.count))
    rng.shuffle(picked)

    questions, seen = [], []
    for question in picked:
        shown, order = _shuffled_items(question, rng)
        questions.append(shown)
        seen.append(SeenQuestion(question_id=shown.id, version=shown.version, item_order=order))
    return Paper(seed=seed, questions=tuple(questions), seen=tuple(seen))
