"""Recipes and the per-lab pool builder: written test-first."""

import random

import pytest
from exam_core.enums import Difficulty, QuestionType
from exam_core.questions import materialize
from exam_core.questions.true_false import TrueFalseDraft
from exam_core.recipe import (
    PoolError,
    PoolIssueCode,
    Recipe,
    RecipeRule,
    build_pool,
    pool_overlap,
)
from pydantic import ValidationError


def _tf_bank(spec: dict[tuple[int, str], int]):
    """{(chapter, difficulty): count} of true/false questions."""
    bank = []
    for (chapter, difficulty), count in spec.items():
        for n in range(count):
            draft = TrueFalseDraft(
                chapter=chapter, difficulty=difficulty, text=f"s{n}", correct=True
            )
            authored = materialize(
                draft, question_id=f"q-{chapter}-{difficulty}-{n}", version=1, subject="CS101"
            )
            bank.append(authored.question)
    return bank


TF = QuestionType.TRUE_FALSE


def test_recipe_validation() -> None:
    recipe = Recipe(rules=(RecipeRule(type=TF, chapter=2, count=4), RecipeRule(type=TF, count=1)))
    assert recipe.total_questions == 5
    with pytest.raises(ValidationError):
        Recipe(rules=())
    with pytest.raises(ValidationError):
        RecipeRule(type=TF, count=0)


def test_pool_follows_recipe_with_factor_and_tags_rules() -> None:
    bank = _tf_bank({(1, "easy"): 10, (2, "hard"): 10})
    recipe = Recipe(
        rules=(
            RecipeRule(type=TF, chapter=1, count=2),
            RecipeRule(type=TF, chapter=2, difficulty=Difficulty.HARD, count=3),
        )
    )
    plan = build_pool(recipe, bank, pool_factor=2.0, rng=random.Random(1))
    by_rule = {i: [e.question for e in plan.entries if e.rule_index == i] for i in (0, 1)}
    assert len(by_rule[0]) == 4 and all(q.chapter == 1 for q in by_rule[0])
    assert len(by_rule[1]) == 6 and all(q.difficulty is Difficulty.HARD for q in by_rule[1])
    assert plan.issues == []


def test_overlapping_rules_never_share_a_question() -> None:
    bank = _tf_bank({(1, "easy"): 6})
    recipe = Recipe(rules=(RecipeRule(type=TF, count=2), RecipeRule(type=TF, chapter=1, count=2)))
    plan = build_pool(recipe, bank, pool_factor=1.5, rng=random.Random(2))
    ids = [e.question.id for e in plan.entries]
    assert len(ids) == len(set(ids)) == 6


def test_different_labs_get_different_pools() -> None:
    bank = _tf_bank({(1, "easy"): 40})
    recipe = Recipe(rules=(RecipeRule(type=TF, count=5),))
    a = build_pool(recipe, bank, pool_factor=2.0, rng=random.Random(10))
    b = build_pool(recipe, bank, pool_factor=2.0, rng=random.Random(11))
    assert pool_overlap(a, b) < 1.0


def test_thin_bank_warns_and_impossible_rule_errors() -> None:
    bank = _tf_bank({(1, "easy"): 5, (2, "easy"): 1})
    thin = build_pool(
        Recipe(rules=(RecipeRule(type=TF, chapter=1, count=3),)),
        bank,
        pool_factor=2.0,
        rng=random.Random(3),
    )
    codes = {i.code for i in thin.issues}
    assert PoolIssueCode.THIN_POOL in codes  # 5 available, 6 wanted
    assert PoolIssueCode.SAME_QUESTIONS_EVERY_LAB in codes  # every candidate used
    assert len(thin.entries) == 5

    with pytest.raises(PoolError) as exc:
        build_pool(
            Recipe(
                rules=(
                    RecipeRule(type=TF, chapter=2, count=2),
                    RecipeRule(type=QuestionType.MCQ, count=1),
                )
            ),
            bank,
            pool_factor=2.0,
            rng=random.Random(4),
        )
    assert [(i.rule_index, i.code) for i in exc.value.issues] == [
        (0, PoolIssueCode.NOT_ENOUGH_QUESTIONS),
        (1, PoolIssueCode.NOT_ENOUGH_QUESTIONS),
    ]
    assert exc.value.issues[0].available == 1 and exc.value.issues[0].needed == 2


def test_competing_rules_are_served_most_constrained_first() -> None:
    # 3 chapter-1 questions: the specific rule needs 2 of them; the broad rule can use anything
    bank = _tf_bank({(1, "easy"): 3, (2, "easy"): 5})
    recipe = Recipe(rules=(RecipeRule(type=TF, count=3), RecipeRule(type=TF, chapter=1, count=2)))
    plan = build_pool(recipe, bank, pool_factor=1.0, rng=random.Random(5))
    specific = [e.question for e in plan.entries if e.rule_index == 1]
    assert len(specific) == 2 and all(q.chapter == 1 for q in specific)
    assert not any(i.code is PoolIssueCode.NOT_ENOUGH_QUESTIONS for i in plan.issues)
