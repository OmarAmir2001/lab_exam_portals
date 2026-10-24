"""The question-type registry.

Adding a type means: write one module (models, grader, sheet, row parser), add a
`QuestionTypeSpec` for it below and add its models to the three unions. The import-time
checks at the bottom fail loudly if any of those steps is missed.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Self, get_args

from pydantic import Field, model_validator

from exam_core.enums import GradeStatus, QuestionType
from exam_core.questions import mcq, true_false, word_bank
from exam_core.questions.base import (
    AnswerBase,
    DraftBase,
    GradeResult,
    IdFactory,
    KeyBase,
    QuestionBase,
    Strict,
    make_result,
    random_item_id,
)
from exam_core.spreadsheet.rows import RowReader
from exam_core.spreadsheet.spec import SheetSpec


@dataclass(frozen=True)
class QuestionTypeSpec:
    type: QuestionType
    question_model: type[QuestionBase]
    key_model: type[KeyBase]
    answer_model: type[AnswerBase]
    draft_model: type[DraftBase]
    sheet: SheetSpec
    parse_row: Callable[[RowReader], DraftBase | None]
    materialize: Callable[..., tuple[Any, Any]]
    check_key: Callable[[Any, Any], None]
    grade: Callable[[Any, Any, Any], GradeResult]
    to_row: Callable[[Any, Any], dict[str, Any]]


def _spec(qtype: QuestionType, module: Any, prefix: str) -> QuestionTypeSpec:
    return QuestionTypeSpec(
        type=qtype,
        question_model=getattr(module, f"{prefix}Question"),
        key_model=getattr(module, f"{prefix}Key"),
        answer_model=getattr(module, f"{prefix}Answer"),
        draft_model=getattr(module, f"{prefix}Draft"),
        sheet=module.SHEET,
        parse_row=module.parse_row,
        materialize=module.materialize,
        check_key=module.check_key,
        grade=module.grade,
        to_row=module.to_row,
    )


REGISTRY: dict[QuestionType, QuestionTypeSpec] = {
    spec.type: spec
    for spec in (
        _spec(QuestionType.MCQ, mcq, "Mcq"),
        _spec(QuestionType.TRUE_FALSE, true_false, "TrueFalse"),
        _spec(QuestionType.WORD_BANK, word_bank, "WordBank"),
    )
}

PublicQuestion = Annotated[
    mcq.McqQuestion | true_false.TrueFalseQuestion | word_bank.WordBankQuestion,
    Field(discriminator="type"),
]
AnswerKey = Annotated[
    mcq.McqKey | true_false.TrueFalseKey | word_bank.WordBankKey,
    Field(discriminator="type"),
]
StudentAnswer = Annotated[
    mcq.McqAnswer | true_false.TrueFalseAnswer | word_bank.WordBankAnswer,
    Field(discriminator="type"),
]


def _union_members(union: Any) -> set[type]:
    return set(get_args(get_args(union)[0]))


if set(REGISTRY) != set(QuestionType):
    raise RuntimeError(f"question types without a spec: {set(QuestionType) - set(REGISTRY)}")
for _union, _attr in (
    (PublicQuestion, "question_model"),
    (AnswerKey, "key_model"),
    (StudentAnswer, "answer_model"),
):
    if _union_members(_union) != {getattr(s, _attr) for s in REGISTRY.values()}:
        raise RuntimeError(f"a registered {_attr} is missing from its union")


class AuthoredQuestion(Strict):
    """A question with its key, as stored at the distributor. Never sent to a lab."""

    question: PublicQuestion
    key: AnswerKey

    @model_validator(mode="after")
    def _key_fits_question(self) -> Self:
        q, k = self.question, self.key
        if k.type is not q.type:
            raise ValueError("key type does not match question type")
        if (k.question_id, k.version) != (q.id, q.version):
            raise ValueError("key belongs to a different question or version")
        REGISTRY[q.type].check_key(q, k)
        return self


def materialize(
    draft: DraftBase,
    *,
    question_id: str,
    version: int,
    subject: str,
    image: str | None = None,
    new_id: IdFactory = random_item_id,
) -> AuthoredQuestion:
    """Turn a validated draft into a stored question with fresh, opaque option/word IDs."""
    question, key = REGISTRY[draft.type].materialize(
        draft, question_id=question_id, version=version, subject=subject, image=image, new_id=new_id
    )
    return AuthoredQuestion(question=question, key=key)


def grade(question: QuestionBase, key: KeyBase, answer: AnswerBase | None) -> GradeResult:
    """Score one answer. Unanswered scores 0; it is never an error."""
    if (key.type, key.question_id, key.version) != (question.type, question.id, question.version):
        raise ValueError("key does not belong to this question")
    if answer is not None and answer.type is not question.type:
        return make_result(question, GradeStatus.INVALID, reason="answer type mismatch")
    return REGISTRY[question.type].grade(question, key, answer)
