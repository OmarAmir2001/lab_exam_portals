"""Answer validation against the question shown: written test-first."""

import pytest
from exam_core.answers import InvalidAnswer, validate_answer
from exam_core.enums import McqSelection
from exam_core.questions import McqAnswer, TrueFalseAnswer, WordBankAnswer

from tests.exam_core.factories import mcq, true_false, word_bank


def test_valid_answers_pass() -> None:
    q = mcq().question
    validate_answer(q, McqAnswer(selected_option_ids=(q.options[1].id,)))
    validate_answer(q, McqAnswer())  # clearing an answer is allowed
    validate_answer(true_false().question, TrueFalseAnswer(value=False))
    wb = word_bank().question
    validate_answer(wb, WordBankAnswer(blanks={1: wb.bank[0].id, 3: wb.bank[1].id}))


@pytest.mark.parametrize(
    "build",
    [
        lambda: (mcq().question, TrueFalseAnswer(value=True)),  # wrong type
        lambda: (mcq().question, McqAnswer(selected_option_ids=("ffffffffffff",))),
        lambda: (
            (q := mcq().question),
            McqAnswer(selected_option_ids=(q.options[0].id, q.options[1].id)),  # 2 on single
        ),
        lambda: ((q := word_bank().question), WordBankAnswer(blanks={4: q.bank[0].id})),
        lambda: (word_bank().question, WordBankAnswer(blanks={1: "ffffffffffff"})),
        lambda: (
            (q := word_bank().question),
            WordBankAnswer(blanks={1: q.bank[0].id, 2: q.bank[0].id}),  # reuse not allowed
        ),
    ],
)
def test_invalid_answers_are_refused(build) -> None:
    question, answer = build()
    with pytest.raises(InvalidAnswer):
        validate_answer(question, answer)


def test_multiple_selection_and_reuse_when_allowed() -> None:
    q = mcq(correct=(0, 1), selection=McqSelection.MULTIPLE).question
    validate_answer(q, McqAnswer(selected_option_ids=(q.options[0].id, q.options[2].id)))
    wb = word_bank(text="[1] then [2]", words=("go", "go"), extra=("stop",), allow_reuse=True)
    word = wb.question.bank[0].id
    validate_answer(wb.question, WordBankAnswer(blanks={1: word, 2: word}))
