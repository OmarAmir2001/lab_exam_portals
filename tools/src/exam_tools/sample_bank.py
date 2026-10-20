"""Generate a synthetic question bank (with answer keys) for development and tests.

The output is generated on demand and never committed (answer keys must not live in the
repo). It follows the brief's question fields (§5) and mixes Arabic and English text so
direction handling is exercised from the start. Phase 1 validates it against the
`exam_core` question models and converts it to the Excel template.
"""

import json
import random
from pathlib import Path
from typing import Any

from exam_tools.fsutil import write_atomic

SAMPLE_BANK_FORMAT_VERSION = 1

SUBJECTS = {
    "CS101": "Introduction to Programming",
    "IS201": "Database Systems",
}
CHAPTERS = (1, 2, 3, 4)
DIFFICULTIES = ("easy", "medium", "hard")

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


def _mcq(rng: random.Random, qid: str, *, arabic: bool, multiple: bool) -> dict[str, Any]:
    terms = _TERMS_AR if arabic else _TERMS_EN
    term, meaning = rng.choice(terms)
    distractors = rng.sample([t for t, _ in terms if t != term], 3)
    options = [{"id": f"{qid}-o{i}", "text": t} for i, t in enumerate([term, *distractors])]
    correct = [options[0]["id"]]
    if multiple:
        correct.append(options[1]["id"])
        text = (
            f'اختر كل ما ينطبق: أيها يرتبط بـ "{meaning}"؟ (SQL / Python)'
            if arabic
            else f"Select all that apply: which relate to '{meaning}'?"
        )
    else:
        text = f'ما المصطلح الذي يعني "{meaning}"؟' if arabic else f"Which term means '{meaning}'?"
    return {
        "type": "mcq",
        "text": text,
        "dir": "rtl" if arabic else "ltr",
        "options": options,
        "selection": "multiple" if multiple else "single",
        "scoring": "per_item" if multiple else "all_or_nothing",
        "key": {"correct_option_ids": correct},
    }


def _true_false(rng: random.Random, *, arabic: bool) -> dict[str, Any]:
    terms = _TERMS_AR if arabic else _TERMS_EN
    (term, meaning), (_, other_meaning) = rng.sample(terms, 2)
    correct = rng.random() < 0.5
    shown = meaning if correct else other_meaning
    text = f"{term}: {shown}" if arabic else f"A {term} is {shown}."
    return {
        "type": "true_false",
        "text": text,
        "dir": "rtl" if arabic else "ltr",
        "key": {"correct": correct},
    }


def _word_bank(rng: random.Random, qid: str, *, arabic: bool) -> dict[str, Any]:
    terms = _TERMS_AR if arabic else _TERMS_EN
    picked = rng.sample(terms, 4)
    first, second = picked[0], picked[1]
    if arabic:
        text = f"[1] هو {first[1]}، و [2] {second[1]}."
    else:
        text = f"A [1] is {first[1]}, and a [2] {second[1]}."
    bank = [{"id": f"{qid}-w{i}", "text": t} for i, (t, _) in enumerate(picked)]
    return {
        "type": "word_bank",
        "text": text,
        "dir": "rtl" if arabic else "ltr",
        "bank": bank,
        "allow_reuse": False,
        "scoring": "per_blank",
        "key": {"blanks": {"1": bank[0]["id"], "2": bank[1]["id"]}},
    }


def generate_sample_bank(seed: int = 2026, per_chapter: int = 12) -> dict[str, Any]:
    """Deterministic for a given seed. Roughly half MCQ, a third true/false, the rest word bank."""
    rng = random.Random(seed)  # noqa: S311 - synthetic test data, not security-relevant
    questions: list[dict[str, Any]] = []
    for subject in SUBJECTS:
        for chapter in CHAPTERS:
            for n in range(per_chapter):
                qid = f"{subject}-c{chapter}-q{n:02d}"
                arabic = rng.random() < 0.4
                roll = n % 6
                if roll < 3:
                    body = _mcq(rng, qid, arabic=arabic, multiple=roll == 2)
                elif roll < 5:
                    body = _true_false(rng, arabic=arabic)
                else:
                    body = _word_bank(rng, qid, arabic=arabic)
                questions.append(
                    {
                        "id": qid,
                        "version": 1,
                        "subject": subject,
                        "chapter": chapter,
                        "difficulty": rng.choice(DIFFICULTIES),
                        "image": None,
                        "points": 1,
                        **body,
                    }
                )
    return {
        "format_version": SAMPLE_BANK_FORMAT_VERSION,
        "sample": True,
        "seed": seed,
        "subjects": SUBJECTS,
        "questions": questions,
    }


def write_sample_bank(path: Path, seed: int = 2026, per_chapter: int = 12) -> int:
    bank = generate_sample_bank(seed=seed, per_chapter=per_chapter)
    write_atomic(path, json.dumps(bank, ensure_ascii=False, indent=2).encode("utf-8"))
    return len(bank["questions"])
