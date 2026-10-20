from decimal import Decimal

import pytest
from exam_core.enums import GradeStatus, McqScoring, McqSelection, WordBankScoring
from exam_core.questions import (
    McqAnswer,
    TrueFalseAnswer,
    WordBankAnswer,
    grade,
)
from exam_core.questions.word_bank import WordBankQuestion

from tests.exam_core.factories import mcq, true_false, word_bank


def _ids(authored, *indexes):
    return tuple(authored.question.options[i].id for i in indexes)


# ---- MCQ ---------------------------------------------------------------------------------


def test_mcq_single_correct_wrong_unanswered() -> None:
    q = mcq(points=2)
    right = grade(q.question, q.key, McqAnswer(selected_option_ids=_ids(q, 0)))
    assert (right.status, right.score, right.max_score) == (
        GradeStatus.CORRECT,
        Decimal("2.0000"),
        Decimal(2),
    )
    wrong = grade(q.question, q.key, McqAnswer(selected_option_ids=_ids(q, 1)))
    assert (wrong.status, wrong.score) == (GradeStatus.INCORRECT, 0)
    for answer in (None, McqAnswer()):
        blank = grade(q.question, q.key, answer)
        assert (blank.status, blank.score) == (GradeStatus.UNANSWERED, 0)


def test_mcq_single_with_two_picks_or_unknown_id_is_invalid_and_zero() -> None:
    q = mcq()
    two = grade(q.question, q.key, McqAnswer(selected_option_ids=_ids(q, 0, 1)))
    assert (two.status, two.score) == (GradeStatus.INVALID, 0)
    unknown = grade(q.question, q.key, McqAnswer(selected_option_ids=("ffffffffffff",)))
    assert (unknown.status, unknown.score) == (GradeStatus.INVALID, 0)


def test_mcq_multiple_all_or_nothing() -> None:
    q = mcq(correct=(0, 2), selection=McqSelection.MULTIPLE)
    assert grade(q.question, q.key, McqAnswer(selected_option_ids=_ids(q, 2, 0))).status is (
        GradeStatus.CORRECT
    )
    subset = grade(q.question, q.key, McqAnswer(selected_option_ids=_ids(q, 0)))
    assert (subset.status, subset.score) == (GradeStatus.INCORRECT, 0)


@pytest.mark.parametrize(
    "picked, status, score",
    [
        ((0,), GradeStatus.PARTIAL, "0.5000"),  # 1 right of 2
        ((0, 1), GradeStatus.INCORRECT, "0.0000"),  # 1 right - 1 wrong
        ((0, 1, 2, 3), GradeStatus.INCORRECT, "0.0000"),  # tick everything: 2 - 2
        ((0, 2, 3), GradeStatus.PARTIAL, "0.5000"),  # 2 - 1
        ((0, 2), GradeStatus.CORRECT, "1.0000"),
    ],
)
def test_mcq_per_item(picked, status, score) -> None:
    q = mcq(correct=(0, 2), selection=McqSelection.MULTIPLE, scoring=McqScoring.PER_ITEM)
    result = grade(q.question, q.key, McqAnswer(selected_option_ids=_ids(q, *picked)))
    assert (result.status, result.score) == (status, Decimal(score))


def test_mcq_grading_ignores_display_order() -> None:
    """Answers are option IDs, so a shuffled display cannot cause mis-grading."""
    q = mcq(correct=(3,))
    shuffled = q.question.model_copy(update={"options": tuple(reversed(q.question.options))})
    result = grade(shuffled, q.key, McqAnswer(selected_option_ids=_ids(q, 3)))
    assert result.status is GradeStatus.CORRECT


# ---- True / false ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "correct, value, status",
    [
        (True, True, GradeStatus.CORRECT),
        (False, False, GradeStatus.CORRECT),
        (True, False, GradeStatus.INCORRECT),
        (False, None, GradeStatus.UNANSWERED),
    ],
)
def test_true_false(correct, value, status) -> None:
    q = true_false(correct)
    assert grade(q.question, q.key, TrueFalseAnswer(value=value)).status is status


# ---- Word bank ---------------------------------------------------------------------------


def _word(question: WordBankQuestion, text: str) -> str:
    return next(w.id for w in question.bank if w.text == text)


def test_word_bank_per_blank_partial_credit() -> None:
    q = word_bank(points=3)
    w = lambda t: _word(q.question, t)  # noqa: E731
    two_right = WordBankAnswer(blanks={1: w("loop"), 2: w("variable"), 3: w("index")})
    result = grade(q.question, q.key, two_right)
    assert (result.status, result.score) == (GradeStatus.PARTIAL, Decimal("2.0000"))
    assert result.detail["right_blanks"] == [1, 2]

    one_right = WordBankAnswer(blanks={2: w("variable")})
    assert grade(q.question, q.key, one_right).score == Decimal("1.0000")

    full = WordBankAnswer(blanks={1: w("loop"), 2: w("variable"), 3: w("compiler")})
    assert grade(q.question, q.key, full).status is GradeStatus.CORRECT


def test_word_bank_partial_score_rounds_consistently() -> None:
    q = word_bank(points=1)
    answer = WordBankAnswer(blanks={1: _word(q.question, "loop")})
    assert grade(q.question, q.key, answer).score == Decimal("0.3333")


def test_word_bank_all_or_nothing() -> None:
    q = word_bank(scoring=WordBankScoring.ALL_OR_NOTHING)
    answer = WordBankAnswer(blanks={1: _word(q.question, "loop"), 2: _word(q.question, "variable")})
    result = grade(q.question, q.key, answer)
    assert (result.status, result.score) == (GradeStatus.INCORRECT, 0)


def test_word_bank_unanswered_and_invalid() -> None:
    q = word_bank()
    assert grade(q.question, q.key, WordBankAnswer()).status is GradeStatus.UNANSWERED
    assert grade(q.question, q.key, None).status is GradeStatus.UNANSWERED
    bad_word = WordBankAnswer(blanks={1: "ffffffffffff"})
    assert grade(q.question, q.key, bad_word).status is GradeStatus.INVALID
    bad_blank = WordBankAnswer(blanks={5: _word(q.question, "loop")})
    assert grade(q.question, q.key, bad_blank).status is GradeStatus.INVALID


# ---- Cross-type rules --------------------------------------------------------------------


def test_answer_of_another_type_is_invalid_not_an_error() -> None:
    q = mcq()
    result = grade(q.question, q.key, TrueFalseAnswer(value=True))
    assert (result.status, result.score) == (GradeStatus.INVALID, 0)


def test_key_of_another_question_is_a_programming_error() -> None:
    a, b = mcq(), true_false()
    with pytest.raises(ValueError, match="does not belong"):
        grade(a.question, b.key, None)
    newer = a.key.model_copy(update={"version": 2})
    with pytest.raises(ValueError):
        grade(a.question, newer, None)
