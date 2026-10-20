"""Generate a synthetic question bank (with answer keys) for development and tests.

The output is generated on demand and never committed (answer keys must not live in the
repo). Questions are built from `exam_core` drafts, so they pass the same validation as a
doctor's upload, and about 40% are Arabic so text direction is exercised from the start.
"""

import json
import random
from pathlib import Path
from typing import Any

from exam_core.enums import (
    Difficulty,
    McqScoring,
    McqSelection,
    QuestionType,
    TextDirection,
    WordBankScoring,
)
from exam_core.questions import AuthoredQuestion, materialize
from exam_core.questions.base import DraftBase
from exam_core.questions.mcq import McqDraft
from exam_core.questions.true_false import TrueFalseDraft
from exam_core.questions.word_bank import WordBankDraft
from exam_core.spreadsheet.template import build_template

from exam_tools.fsutil import write_atomic

SAMPLE_BANK_FORMAT_VERSION = 1

SUBJECTS = {
    "CS101": "Introduction to Programming",
    "IS201": "Database Systems",
}
CHAPTERS = (1, 2, 3, 4)

_TERMS_EN = [
    ("variable", "a named storage location"),
    ("loop", "repeats a block of code"),
    ("function", "a reusable block of code"),
    ("compiler", "translates source code to machine code"),
    ("primary key", "uniquely identifies a row"),
    ("foreign key", "references a row in another table"),
    ("index", "speeds up lookups"),
    ("transaction", "a unit of work that is all-or-nothing"),
]
_TERMS_AR = [
    ("المتغير", "مكان تخزين له اسم"),
    ("الحلقة", "تكرر مجموعة من التعليمات"),
    ("الدالة", "مجموعة تعليمات يمكن إعادة استخدامها"),
    ("المترجم", "يحول الكود المصدري إلى لغة الآلة"),
    ("المفتاح الأساسي", "يميز كل صف بشكل فريد"),
    ("الفهرس", "يسرّع عملية البحث"),
]


def _mcq(rng: random.Random, common: dict[str, Any], arabic: bool, multiple: bool) -> McqDraft:
    terms = _TERMS_AR if arabic else _TERMS_EN
    term, meaning = rng.choice(terms)
    distractors = rng.sample([t for t, _ in terms if t != term], 3)
    options = [term, *distractors]
    rng.shuffle(options)
    correct = [options.index(term)]
    if multiple:
        correct = sorted({correct[0], (correct[0] + 1) % len(options)})
        text = (
            f'اختر كل ما ينطبق: أيها يرتبط بـ "{meaning}"؟ (SQL / Python)'
            if arabic
            else f"Select all that apply: which relate to '{meaning}'?"
        )
    else:
        text = f'ما المصطلح الذي يعني "{meaning}"؟' if arabic else f"Which term means '{meaning}'?"
    return McqDraft(
        **common,
        text=text,
        options=tuple(options),
        correct=tuple(correct),
        selection=McqSelection.MULTIPLE if multiple else McqSelection.SINGLE,
        scoring=McqScoring.PER_ITEM if multiple else McqScoring.ALL_OR_NOTHING,
    )


def _true_false(rng: random.Random, common: dict[str, Any], arabic: bool) -> TrueFalseDraft:
    terms = _TERMS_AR if arabic else _TERMS_EN
    (term, meaning), (_, other_meaning) = rng.sample(terms, 2)
    correct = rng.random() < 0.5
    shown = meaning if correct else other_meaning
    text = f"{term}: {shown}" if arabic else f"A {term} is {shown}."
    return TrueFalseDraft(**common, text=text, correct=correct)


def _word_bank(rng: random.Random, common: dict[str, Any], arabic: bool) -> WordBankDraft:
    terms = _TERMS_AR if arabic else _TERMS_EN
    first, second, *extra = rng.sample(terms, 4)
    if arabic:
        text = f"[1] هو {first[1]}، و [2] {second[1]}."
    else:
        text = f"A [1] is {first[1]}, and a [2] {second[1]}."
    return WordBankDraft(
        **common,
        text=text,
        blank_words=(first[0], second[0]),
        extra_words=tuple(t for t, _ in extra),
        scoring=WordBankScoring.PER_BLANK,
    )


def generate_sample_bank(seed: int = 2026, per_chapter: int = 12) -> list[AuthoredQuestion]:
    """Deterministic for a given seed: half MCQ, a third true/false, the rest word bank."""
    rng = random.Random(seed)  # noqa: S311 - synthetic test data, not security-relevant

    def new_id() -> str:
        return f"{rng.getrandbits(48):012x}"

    bank: list[AuthoredQuestion] = []
    for subject in SUBJECTS:
        for chapter in CHAPTERS:
            for n in range(per_chapter):
                arabic = rng.random() < 0.4
                common = {
                    "chapter": chapter,
                    "difficulty": rng.choice(list(Difficulty)),
                    "dir": TextDirection.RTL if arabic else TextDirection.LTR,
                }
                roll = n % 6
                draft: DraftBase
                if roll < 3:
                    draft = _mcq(rng, common, arabic, multiple=roll == 2)
                elif roll < 5:
                    draft = _true_false(rng, common, arabic)
                else:
                    draft = _word_bank(rng, common, arabic)
                bank.append(
                    materialize(
                        draft,
                        question_id=f"{subject}-c{chapter}-q{n:02d}",
                        version=1,
                        subject=subject,
                        new_id=new_id,
                    )
                )
    return bank


def write_sample_bank(path: Path, seed: int = 2026, per_chapter: int = 12) -> int:
    """JSON: the authored questions (with keys). For development only."""
    bank = generate_sample_bank(seed=seed, per_chapter=per_chapter)
    payload = {
        "format_version": SAMPLE_BANK_FORMAT_VERSION,
        "sample": True,
        "seed": seed,
        "subjects": SUBJECTS,
        "questions": [q.model_dump(mode="json") for q in bank],
    }
    write_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    return len(bank)


def write_sample_template(path: Path, subject: str, seed: int = 2026, per_chapter: int = 12) -> int:
    """A filled .xlsx upload for one subject, as a doctor would send it (no IDs: new questions)."""
    bank = [
        q
        for q in generate_sample_bank(seed=seed, per_chapter=per_chapter)
        if q.question.subject == subject
    ]
    data = build_template(
        subject, list(QuestionType), CHAPTERS, existing=[(q, None) for q in bank], include_ids=False
    )
    write_atomic(path, data)
    return len(bank)
