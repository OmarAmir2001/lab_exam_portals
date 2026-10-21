"""Per-student draw and shuffle: written test-first."""

import pytest
from exam_core.draw import DrawError, draw_paper, new_seed
from exam_core.enums import GradeStatus, QuestionType
from exam_core.questions import McqAnswer, grade
from exam_core.recipe import PoolEntry, Recipe, RecipeRule

from tests.exam_core.factories import mcq, true_false, word_bank


def _pool():
    authored = []
    entries = []
    for n in range(6):
        q = mcq(options=("a", "b", "c", "d", "e"), correct=(0,))
        q = q.model_copy(
            update={
                "question": q.question.model_copy(update={"id": f"m{n}"}),
                "key": q.key.model_copy(update={"question_id": f"m{n}"}),
            }
        )
        authored.append(q)
        entries.append(PoolEntry(rule_index=0, question=q.question))
    for n in range(4):
        q = true_false()
        q = q.model_copy(update={"question": q.question.model_copy(update={"id": f"t{n}"})})
        entries.append(PoolEntry(rule_index=1, question=q.question))
    wb = word_bank()
    entries.append(PoolEntry(rule_index=2, question=wb.question))
    return entries, {a.question.id: a for a in authored}


RECIPE = Recipe(
    rules=(
        RecipeRule(type=QuestionType.MCQ, count=3),
        RecipeRule(type=QuestionType.TRUE_FALSE, count=2),
        RecipeRule(type=QuestionType.WORD_BANK, count=1),
    )
)


def test_draw_follows_the_recipe_without_repeats() -> None:
    entries, _ = _pool()
    paper = draw_paper(entries, RECIPE, new_seed())
    types = [q.type for q in paper.questions]
    assert types.count(QuestionType.MCQ) == 3
    assert types.count(QuestionType.TRUE_FALSE) == 2
    assert types.count(QuestionType.WORD_BANK) == 1
    assert len({q.id for q in paper.questions}) == 6
    assert len(paper.seen) == 6


def test_same_seed_same_paper_different_seeds_differ() -> None:
    entries, _ = _pool()
    seed = new_seed()
    assert draw_paper(entries, RECIPE, seed) == draw_paper(entries, RECIPE, seed)
    papers = {
        tuple(
            (q.id, tuple(o.id for o in getattr(q, "options", ())))
            for q in draw_paper(entries, RECIPE, new_seed()).questions
        )
        for _ in range(20)
    }
    assert len(papers) > 1


def test_options_are_shuffled_and_recorded_and_grading_still_works() -> None:
    entries, authored = _pool()
    orders = set()
    for _ in range(20):
        paper = draw_paper(entries, RECIPE, new_seed())
        for question, seen in zip(paper.questions, paper.seen, strict=True):
            assert (seen.question_id, seen.version) == (question.id, question.version)
            if question.type is QuestionType.MCQ:
                assert seen.item_order == tuple(o.id for o in question.options)
                orders.add(seen.item_order)
                key = authored[question.id].key
                pick = McqAnswer(selected_option_ids=key.correct_option_ids)
                assert (
                    grade(authored[question.id].question, key, pick).status is GradeStatus.CORRECT
                )
            if question.type is QuestionType.WORD_BANK:
                assert seen.item_order == tuple(w.id for w in question.bank)
    assert len(orders) > 1


def test_seed_format_and_thin_pool_error() -> None:
    seed = new_seed()
    assert len(seed) == 32 and int(seed, 16) >= 0
    entries, _ = _pool()
    greedy = Recipe(rules=(RecipeRule(type=QuestionType.MCQ, count=7),))
    with pytest.raises(DrawError):
        draw_paper(entries, greedy, seed)
    with pytest.raises(ValueError):
        draw_paper(entries, RECIPE, "not-a-seed")
