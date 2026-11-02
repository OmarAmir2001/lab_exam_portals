"""Ten filled example rows per question sheet: a blank template comes with them in rows 2-11,
each explained in a note on its first cell. The doctor overwrites or deletes them; a row still
exactly as its example (every column but the chapter) is refused on upload, so examples never
become questions. A test checks every example is a valid question once anything is changed.
"""

from typing import Any

from exam_core.enums import QuestionType

EXAMPLE_PREFIX = "Example "  # sheets from older templates (examples on their own sheet): skipped
EXAMPLE_IMAGE = "cpu_diagram.png"  # the one example that uses a picture

# "chapter" here is 1, 2 or 3: the template maps it onto the subject's own chapters.
Example = tuple[dict[str, Any], str]

MCQ: list[Example] = [
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "question": "Which keyword defines a function in Python?",
            "option_a": "def",
            "option_b": "func",
            "option_c": "function",
            "option_d": "lambda",
            "correct": "A",
        },
        "The simplest row: four options, one correct letter. Selection, scoring, points and "
        "direction are left empty, so their defaults apply (single, all_or_nothing, 1, auto).",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "question": "ما ناتج 7 // 2 في بايثون؟",
            "option_a": "3",
            "option_b": "3.5",
            "option_c": "4",
            "correct": "A",
            "dir": "rtl",
        },
        "Arabic question: Direction rtl. Only three options: leave D, E and F empty.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "medium",
            "question": "Which of these are Python data types?",
            "option_a": "list",
            "option_b": "array",
            "option_c": "dict",
            "option_d": "tuple",
            "correct": "A,C,D",
            "selection": "multiple",
            "scoring": "all_or_nothing",
        },
        "Several correct answers: letters separated by commas, Selection multiple. "
        "all_or_nothing: the mark only if exactly A, C and D are ticked.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "medium",
            "question": "Which are valid loop statements in C?",
            "option_a": "for",
            "option_b": "while",
            "option_c": "repeat",
            "option_d": "do ... while",
            "option_e": "loop",
            "correct": "A,B,D",
            "selection": "multiple",
            "scoring": "per_item",
            "points": 3,
        },
        "per_item scoring: part marks for each right tick (only with Selection multiple). "
        "Worth 3 points. Five options used.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "hard",
            "question": "What is the time complexity of binary "
            "search on a sorted array of n items?",
            "option_a": "O(1)",
            "option_b": "O(log n)",
            "option_c": "O(n)",
            "option_d": "O(n log n)",
            "option_e": "O(n²)",
            "option_f": "O(2ⁿ)",
            "correct": "B",
            "points": 2,
        },
        "All six options (A to F) and a hard question worth 2 points.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "easy",
            "question": "Which part of the CPU in the picture does arithmetic?",
            "option_a": "The ALU",
            "option_b": "The control unit",
            "option_c": "The registers",
            "correct": "A",
            "image": EXAMPLE_IMAGE,
        },
        "A question with a picture: write the file name exactly as it is in the images zip "
        "you upload with this file.",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "medium",
            "question": "أي من الآتي ليس نظام تشغيل؟",
            "option_a": "Linux",
            "option_b": "Windows",
            "option_c": "Oracle Database",
            "option_d": "macOS",
            "correct": "C",
            "dir": "rtl",
        },
        "Arabic question with English options: the question's direction (rtl) applies to the "
        "whole question.",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "medium",
            "question": "Which SQL clause filters groups after GROUP BY?",
            "option_a": "WHERE",
            "option_b": "HAVING",
            "option_c": "ORDER BY",
            "option_d": "LIMIT",
            "correct": "B",
            "selection": "single",
            "dir": "ltr",
        },
        "Every optional column filled in explicitly (Selection single, Direction ltr).",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "hard",
            "question": "Which statements about TCP are true?",
            "option_a": "It is connection-oriented",
            "option_b": "It guarantees delivery order",
            "option_c": "It has no error checking",
            "option_d": "It uses a three-way handshake",
            "correct": "A,B,D",
            "selection": "multiple",
            "scoring": "per_item",
            "points": 2,
        },
        "Longer option texts are fine (up to the limit shown on the header).",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "question": "1 byte = ? bits",
            "option_a": "8",
            "option_b": "16",
            "option_c": "4",
            "option_d": "10",
            "correct": "A",
        },
        "Numbers as options are typed as they are; they stay text.",
    ),
]

TRUE_FALSE: list[Example] = [
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "statement": "Python is case-sensitive.",
            "correct": "TRUE",
        },
        "The simplest row: a statement and TRUE or FALSE.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "statement": "RAM keeps its contents without power.",
            "correct": "FALSE",
        },
        "A false statement: Correct is FALSE.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "medium",
            "statement": "المتغير في بايثون يجب أن يُعلن نوعه قبل استخدامه.",
            "correct": "FALSE",
            "dir": "rtl",
        },
        "Arabic statement: Direction rtl.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "medium",
            "statement": "A primary key may repeat in a table.",
            "correct": "FALSE",
            "points": 2,
        },
        "Worth 2 points instead of the default 1.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "hard",
            "statement": "Every regular language can be recognised by a finite automaton.",
            "correct": "TRUE",
            "dir": "ltr",
        },
        "A hard question with Direction written out (ltr).",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "easy",
            "statement": "The component in the picture is the ALU.",
            "correct": "TRUE",
            "image": EXAMPLE_IMAGE,
        },
        "With a picture from the images zip.",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "medium",
            "statement": "بروتوكول HTTP يعمل فوق TCP.",
            "correct": "TRUE",
            "dir": "rtl",
        },
        "Arabic with English terms inside: still rtl.",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "easy",
            "statement": "An IPv4 address has 32 bits.",
            "correct": "true",
        },
        "true/false in any case works (TRUE, true, True).",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "hard",
            "statement": "Quicksort is O(n log n) in the worst case.",
            "correct": "FALSE",
            "points": 2,
        },
        "A common misconception makes a good false statement.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "medium",
            "statement": "A function can return more than one value in Python (as a tuple).",
            "correct": "TRUE",
        },
        "Optional columns empty: points 1, direction auto.",
    ),
]

WORD_BANK: list[Example] = [
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "sentence": "A [1] repeats code, and a [2] stores a value.",
            "blank_1": "loop",
            "blank_2": "variable",
            "extra_words": "compiler; index",
        },
        "Two blanks [1] and [2], one word each, plus wrong words separated by ;.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "sentence": "The [1] keyword starts a function in Python.",
            "blank_1": "def",
            "extra_words": "class; return; import",
        },
        "One blank is enough.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "medium",
            "sentence": "الحلقة [1] تكرر الأوامر، والمتغير [2] يخزن قيمة.",
            "blank_1": "for",
            "blank_2": "x",
            "extra_words": "print; if",
            "dir": "rtl",
        },
        "Arabic sentence (rtl) with English words in the bank.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "medium",
            "sentence": "In SQL, [1] removes rows, [2] changes them and [3] adds them.",
            "blank_1": "DELETE",
            "blank_2": "UPDATE",
            "blank_3": "INSERT",
            "extra_words": "SELECT; DROP",
            "scoring": "per_blank",
            "points": 3,
        },
        "Three blanks worth 3 points; per_blank gives a part mark for each right blank.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "hard",
            "sentence": "A stack is [1]: last in, first out; a queue is [2]: first in, first out.",
            "blank_1": "LIFO",
            "blank_2": "FIFO",
            "extra_words": "FILO; LILO",
            "scoring": "all_or_nothing",
            "points": 2,
        },
        "all_or_nothing: the mark only if every blank is right.",
    ),
    (
        {
            "chapter": 2,
            "difficulty": "medium",
            "sentence": "A [1] has 8 bits, and 1024 of them make a kilo[2].",
            "blank_1": "byte",
            "blank_2": "byte",
            "extra_words": "word; nibble",
            "allow_reuse": "TRUE",
        },
        "The same word fills two blanks: Allow reuse TRUE (otherwise each word is used once).",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "easy",
            "sentence": "The part labelled in the picture is the [1].",
            "blank_1": "ALU",
            "extra_words": "cache; bus",
            "image": EXAMPLE_IMAGE,
        },
        "With a picture from the images zip.",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "medium",
            "sentence": "HTTP uses port [1] and HTTPS uses port [2].",
            "blank_1": "80",
            "blank_2": "443",
            "extra_words": "21; 22; 8080",
        },
        "Numbers work as words.",
    ),
    (
        {
            "chapter": 3,
            "difficulty": "hard",
            "sentence": "In the OSI model, [1] is layer 3, [2] is layer 4 and [3] is layer 7.",
            "blank_1": "network",
            "blank_2": "transport",
            "blank_3": "application",
            "extra_words": "session; physical; data link",
            "allow_reuse": "FALSE",
            "points": 3,
        },
        "Allow reuse FALSE (the default): each word used at most once.",
    ),
    (
        {
            "chapter": 1,
            "difficulty": "easy",
            "sentence": "A [1] is a named block of code you can call.",
            "blank_1": "function",
        },
        "No extra wrong words: allowed, but adding some makes guessing harder.",
    ),
]

EXAMPLES: dict[QuestionType, list[Example]] = {
    QuestionType.MCQ: MCQ,
    QuestionType.TRUE_FALSE: TRUE_FALSE,
    QuestionType.WORD_BANK: WORD_BANK,
}

# The column holding each row's main text (used by tests and by the help text).
TEXT_COLUMN = {
    QuestionType.MCQ: "question",
    QuestionType.TRUE_FALSE: "statement",
    QuestionType.WORD_BANK: "sentence",
}
_IGNORED = frozenset({"chapter", "id"})  # chapters are mapped onto the subject's own


def _norm(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _key(values: dict[str, Any]) -> frozenset[tuple[str, str]]:
    return frozenset(
        (k, _norm(v)) for k, v in values.items() if k not in _IGNORED and _norm(v) != ""
    )


_EXAMPLE_KEYS = {qtype: frozenset(_key(row) for row, _ in rows) for qtype, rows in EXAMPLES.items()}


def is_example_row(qtype: QuestionType, values: dict[str, Any]) -> bool:
    """The row is still exactly one of the template's examples (every column but the chapter).
    Changing any detail makes it the doctor's own question."""
    return _key(values) in _EXAMPLE_KEYS[qtype]
