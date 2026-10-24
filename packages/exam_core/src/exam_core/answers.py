"""Check a student's answer against the question they were shown, before it is stored.

The portal is untrusted: an answer must be of the question's type and may only refer to that
question's own option or word IDs. Grading treats anything else as invalid too; this check
keeps it out of the database in the first place.
"""

from typing import Any

from exam_core.enums import McqSelection, QuestionType


class InvalidAnswer(ValueError):
    pass


def validate_answer(question: Any, answer: Any) -> None:
    if answer.type is not question.type:
        raise InvalidAnswer("the answer is for another kind of question")
    if question.type is QuestionType.MCQ:
        allowed = {o.id for o in question.options}
        chosen = set(answer.selected_option_ids)
        if not chosen <= allowed:
            raise InvalidAnswer("an option that is not in this question")
        if question.selection is McqSelection.SINGLE and len(chosen) > 1:
            raise InvalidAnswer("only one option may be chosen")
    elif question.type is QuestionType.WORD_BANK:
        blanks = set(range(1, question.blank_count + 1))
        if not set(answer.blanks) <= blanks:
            raise InvalidAnswer("a blank that is not in this question")
        words = list(answer.blanks.values())
        if not set(words) <= {w.id for w in question.bank}:
            raise InvalidAnswer("a word that is not in this question's bank")
        if not question.allow_reuse and len(set(words)) != len(words):
            raise InvalidAnswer("each word may be used only once")
