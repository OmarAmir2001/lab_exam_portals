import json

import pytest
from exam_core.enums import McqScoring, McqSelection, QuestionType
from exam_core.questions import (
    REGISTRY,
    AuthoredQuestion,
    PublicQuestion,
    StudentAnswer,
    TrueFalseKey,
    materialize,
)
from exam_core.questions.mcq import McqDraft
from exam_core.questions.word_bank import WordBankDraft, WordBankQuestion
from exam_core.text import TextError, clean_text
from pydantic import TypeAdapter, ValidationError

from tests.exam_core.factories import counter_ids, mcq, true_false, word_bank

KEY_FIELDS = {"correct", "correct_option_ids", "blanks", "key"}


def _all_keys(obj) -> set[str]:
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _all_keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _all_keys(v)}
    return set()


@pytest.mark.parametrize("factory", [mcq, true_false, word_bank])
def test_public_question_never_contains_answer_fields(factory) -> None:
    authored = factory()
    public = json.loads(authored.question.model_dump_json())
    assert not _all_keys(public) & KEY_FIELDS
    # and a key cannot be smuggled into a public model
    with pytest.raises(ValidationError):
        TypeAdapter(PublicQuestion).validate_python(
            {**public, "correct_option_ids": ["aaaaaaaaaaaa"]}
        )


@pytest.mark.parametrize("factory", [mcq, true_false, word_bank])
def test_round_trip_through_discriminated_unions(factory) -> None:
    authored = factory()
    restored = AuthoredQuestion.model_validate_json(authored.model_dump_json())
    assert restored == authored
    assert type(restored.question) is REGISTRY[authored.question.type].question_model


def test_registry_covers_every_type_and_answer_union_parses() -> None:
    assert set(REGISTRY) == set(QuestionType)
    answer = TypeAdapter(StudentAnswer).validate_python({"type": "true_false", "value": False})
    assert answer.type is QuestionType.TRUE_FALSE


def test_option_and_word_ids_are_opaque_and_unique() -> None:
    q = mcq()
    ids = [o.id for o in q.question.options]
    assert len(set(ids)) == len(ids)
    assert all(len(i) == 12 and int(i, 16) >= 0 for i in ids)
    assert mcq().question.options[0].id != q.question.options[0].id  # random per materialize


def test_word_bank_order_does_not_reveal_right_words() -> None:
    draft = WordBankDraft(
        chapter=1,
        difficulty="easy",
        text="[1] and [2]",
        blank_words=("right1", "right2"),
        extra_words=("wrong1", "wrong2"),
    )
    ids = iter(["zz0001", "aa0002", "mm0003", "bb0004"])  # authoring order: right1, right2, ...
    authored = materialize(draft, question_id="q", version=1, subject="S", new_id=lambda: next(ids))
    assert [w.text for w in authored.question.bank] == ["right2", "wrong2", "wrong1", "right1"]


def test_authored_question_rejects_inconsistent_keys() -> None:
    q = mcq()
    with pytest.raises(ValidationError, match="does not have"):
        AuthoredQuestion(
            question=q.question,
            key=q.key.model_copy(update={"correct_option_ids": ("ffffffffffff",)}),
        )
    with pytest.raises(ValidationError, match="different question or version"):
        AuthoredQuestion(question=q.question, key=q.key.model_copy(update={"version": 2}))
    with pytest.raises(ValidationError, match="type"):
        AuthoredQuestion(
            question=q.question, key=TrueFalseKey(question_id="q-mcq", version=1, correct=True)
        )
    wb = word_bank()
    with pytest.raises(ValidationError, match="every blank"):
        AuthoredQuestion(question=wb.question, key=wb.key.model_copy(update={"blanks": {1: "id"}}))


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"correct": (0, 1)}, "exactly one"),
        ({"correct": (7,)}, "missing option"),
        ({"options": ("only one",)}, "at least 2"),
        ({"scoring": McqScoring.PER_ITEM, "selection": McqSelection.SINGLE}, None),
    ],
)
def test_mcq_draft_rules(kwargs, message) -> None:
    base = {"chapter": 1, "difficulty": "easy", "text": "Q", "options": ("a", "b"), "correct": (0,)}
    if message is None:  # per_item on single is caught when the question is built
        draft = McqDraft(**{**base, **kwargs})
        with pytest.raises(ValidationError, match="per_item"):
            materialize(draft, question_id="q", version=1, subject="S", new_id=counter_ids())
        return
    with pytest.raises(ValidationError, match=message):
        McqDraft(**{**base, **kwargs})


@pytest.mark.parametrize(
    "text, words, extra, message",
    [
        ("no blanks here", ("a",), (), "no blanks"),
        ("[1] and [3]", ("a", "b"), (), "numbered"),
        ("[1] and [1]", ("a", "b"), (), "numbered"),
        ("[1] and [2]", ("a",), (), "exactly one word"),
        ("[1] and [2]", ("same", "Same"), (), "two blanks"),
        ("[1] and [2]", ("a", "b"), ("A",), "also a right answer"),
    ],
)
def test_word_bank_draft_rules(text, words, extra, message) -> None:
    with pytest.raises(ValidationError, match=message):
        WordBankDraft(chapter=1, difficulty="easy", text=text, blank_words=words, extra_words=extra)


def test_word_bank_reuse_allowed_dedupes_bank() -> None:
    authored = word_bank(text="[1] then [2]", words=("go", "go"), extra=("stop",), allow_reuse=True)
    assert sorted(w.text for w in authored.question.bank) == ["go", "stop"]
    assert len(set(authored.key.blanks.values())) == 1


def test_word_bank_public_model_checks_markers() -> None:
    q = word_bank().question.model_dump()
    with pytest.raises(ValidationError):
        WordBankQuestion.model_validate({**q, "text": "now [1] only [3]"})


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("  hello \r\n world ", "hello \n world"),
        ("ما هو المتغير؟ (variable)", "ما هو المتغير؟ (variable)"),
        ("é", "é"),  # NFC
        ("mixed ‏ RLM is fine", "mixed ‏ RLM is fine"),
    ],
)
def test_clean_text_accepts(raw, expected) -> None:
    assert clean_text(raw, 100) == expected


@pytest.mark.parametrize("raw", ["bell\x07", "override ‮ txt", "nul\x00"])
def test_clean_text_rejects_control_and_override(raw) -> None:
    with pytest.raises(TextError):
        clean_text(raw, 100)


def test_clean_text_length_limit() -> None:
    with pytest.raises(TextError, match="limit is 5"):
        clean_text("abcdef", 5)
