"""Small builders for test questions. Everything is generated; nothing real."""

import itertools
from collections.abc import Callable

from exam_core.enums import McqScoring, McqSelection, WordBankScoring
from exam_core.questions import AuthoredQuestion, materialize
from exam_core.questions.mcq import McqDraft
from exam_core.questions.true_false import TrueFalseDraft
from exam_core.questions.word_bank import WordBankDraft


def counter_ids() -> Callable[[], str]:
    counter = itertools.count(1)
    return lambda: f"id{next(counter):04d}"


def mcq(
    *,
    options: tuple[str, ...] = ("alpha", "beta", "gamma", "delta"),
    correct: tuple[int, ...] = (0,),
    selection: McqSelection = McqSelection.SINGLE,
    scoring: McqScoring = McqScoring.ALL_OR_NOTHING,
    points: int = 1,
) -> AuthoredQuestion:
    draft = McqDraft(
        chapter=1,
        difficulty="easy",
        text="Pick one",
        options=options,
        correct=correct,
        selection=selection,
        scoring=scoring,
        points=points,
    )
    return materialize(draft, question_id="q-mcq", version=1, subject="CS101")


def true_false(correct: bool = True) -> AuthoredQuestion:
    draft = TrueFalseDraft(chapter=1, difficulty="easy", text="The sky is blue.", correct=correct)
    return materialize(draft, question_id="q-tf", version=1, subject="CS101")


def word_bank(
    *,
    text: str = "A [1] repeats, a [2] stores, a [3] translates.",
    words: tuple[str, ...] = ("loop", "variable", "compiler"),
    extra: tuple[str, ...] = ("index",),
    scoring: WordBankScoring = WordBankScoring.PER_BLANK,
    allow_reuse: bool = False,
    points: int = 3,
) -> AuthoredQuestion:
    draft = WordBankDraft(
        chapter=1,
        difficulty="medium",
        text=text,
        blank_words=words,
        extra_words=extra,
        scoring=scoring,
        allow_reuse=allow_reuse,
        points=points,
    )
    return materialize(draft, question_id="q-wb", version=1, subject="CS101")
