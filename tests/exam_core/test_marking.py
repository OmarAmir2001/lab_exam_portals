"""Marking a wave: every student's paper against the keys, and the roster count check."""

from decimal import Decimal

import pytest
from exam_core.draw import SeenQuestion
from exam_core.enums import GradeStatus
from exam_core.marking import (
    CountIssueKind,
    MarkingError,
    check_wave,
    mark_student,
    shown_question,
)
from exam_core.questions import McqAnswer, TrueFalseAnswer, WordBankAnswer
from exam_core.results import ResultsCounts, ResultsPayload, SessionStatus, StudentResult

from tests.exam_core.factories import mcq, true_false, word_bank

MCQ = mcq(options=("alpha", "beta", "gamma", "delta"), correct=(2,), points=2)
TF = true_false(correct=False)
WB = word_bank(points=3)
BANK = {(q.question.id, q.question.version): q for q in (MCQ, TF, WB)}


def _word(text: str) -> str:
    return next(w.id for w in WB.question.bank if w.text == text)


def _seen() -> tuple[SeenQuestion, ...]:
    """The order a student was shown: reversed options and bank, questions shuffled."""
    return (
        SeenQuestion(
            question_id=WB.question.id,
            version=1,
            item_order=tuple(w.id for w in reversed(WB.question.bank)),
        ),
        SeenQuestion(
            question_id=MCQ.question.id,
            version=1,
            item_order=tuple(o.id for o in reversed(MCQ.question.options)),
        ),
        SeenQuestion(question_id=TF.question.id, version=1),
    )


def _student(**changes) -> StudentResult:
    base = {
        "student_id": "s1",
        "wave": 1,
        "status": SessionStatus.SUBMITTED,
        "seat": 3,
        "seed": "0" * 32,
        "seen": _seen(),
        "answers": {
            # "gamma" is option index 2 in the bank but was shown second-to-first
            MCQ.question.id: McqAnswer(selected_option_ids=(MCQ.question.options[2].id,)),
            TF.question.id: TrueFalseAnswer(value=False),
            # two of three blanks right
            WB.question.id: WordBankAnswer(
                blanks={1: _word("loop"), 2: _word("compiler"), 3: _word("compiler")}
            ),
        },
    }
    return StudentResult(**(base | changes))


def test_a_paper_is_graded_by_ids_whatever_order_it_was_shown_in() -> None:
    mark = mark_student(_student(), BANK)
    by_id = {r.question_id: r for r in mark.questions}
    assert by_id[MCQ.question.id].status is GradeStatus.CORRECT
    assert by_id[TF.question.id].status is GradeStatus.CORRECT
    assert by_id[WB.question.id].status is GradeStatus.PARTIAL
    assert by_id[WB.question.id].score == Decimal(2)  # per blank: 2 of 3 blanks x 3 points
    assert mark.score == Decimal(2) + Decimal(1) + Decimal(2)
    assert mark.max_score == Decimal(2 + 1 + 3)
    assert [r.question_id for r in mark.questions] == [s.question_id for s in _seen()]


def test_unanswered_questions_score_zero_and_count_towards_the_maximum() -> None:
    mark = mark_student(_student(answers={}, status=SessionStatus.LOCKED_BY_TIMEOUT), BANK)
    assert mark.score == 0 and mark.max_score == 6
    assert {r.status for r in mark.questions} == {GradeStatus.UNANSWERED}


def test_students_who_never_started_have_no_score() -> None:
    for status in (SessionStatus.ABSENT, SessionStatus.CHECKED_IN):
        mark = mark_student(_student(status=status, seen=(), answers={}, seed=None), BANK)
        assert (mark.score, mark.max_score, mark.questions) == (None, None, ())


def test_an_answer_for_a_question_not_shown_is_ignored_and_reported() -> None:
    record = _student(
        seen=_seen()[1:],
        answers=_student().answers,  # still holds an answer for the word-bank question
    )
    mark = mark_student(record, BANK)
    assert mark.ignored_answers == (WB.question.id,)
    assert mark.max_score == 3


def test_a_question_version_missing_from_the_bank_fails_loudly() -> None:
    bank = {k: v for k, v in BANK.items() if k[0] != TF.question.id}
    with pytest.raises(MarkingError, match="q-tf"):
        mark_student(_student(), bank)


def test_the_question_is_rebuilt_in_the_order_the_student_saw() -> None:
    seen = _seen()
    shown_mcq = shown_question(MCQ.question, seen[1])
    assert [o.text for o in shown_mcq.options] == ["delta", "gamma", "beta", "alpha"]
    shown_wb = shown_question(WB.question, seen[0])
    assert [w.id for w in shown_wb.bank] == list(seen[0].item_order)
    assert shown_question(TF.question, seen[2]) == TF.question


def test_an_order_that_does_not_fit_the_question_fails_loudly() -> None:
    wrong = SeenQuestion(question_id=MCQ.question.id, version=1, item_order=("nope0001",))
    with pytest.raises(MarkingError):
        shown_question(MCQ.question, wrong)


# ---- count check --------------------------------------------------------------------------


def _payload(students: list[StudentResult]) -> ResultsPayload:
    statuses = [s.status for s in students]
    return ResultsPayload(
        lab_id="lab-101",
        exam_id="cs101-mid",
        package_id="a" * 32,
        wave=1,
        created_at="2026-10-22T10:00:00Z",
        students=tuple(students),
        counts=ResultsCounts(
            roster=len(students),
            checked_in=sum(s is not SessionStatus.ABSENT for s in statuses),
            submitted=statuses.count(SessionStatus.SUBMITTED),
            locked_by_timeout=statuses.count(SessionStatus.LOCKED_BY_TIMEOUT),
        ),
    )


def _absent(student_id: str, **changes) -> StudentResult:
    return StudentResult(student_id=student_id, wave=1, status=SessionStatus.ABSENT, **changes)


def test_a_wave_with_no_results_is_flagged_missing() -> None:
    issues = check_wave(frozenset({"s1", "s2"}), None)
    assert [i.kind for i in issues] == [CountIssueKind.WAVE_MISSING]


def test_a_complete_wave_has_no_issues() -> None:
    payload = _payload([_student(), _absent("s2")])
    assert check_wave(frozenset({"s1", "s2"}), payload) == []


def test_students_missing_from_results_unexpected_ones_and_desk_additions() -> None:
    payload = _payload(
        [_student(), _absent("s9"), _absent("s7", added_at_desk=True)]  # s2 is not in the file
    )
    issues = {i.kind: i.student_ids for i in check_wave(frozenset({"s1", "s2"}), payload)}
    assert issues == {
        CountIssueKind.STUDENTS_MISSING: ("s2",),
        CountIssueKind.NOT_ON_ROSTER: ("s9",),
        CountIssueKind.ADDED_AT_DESK: ("s7",),
    }
