"""Cleaning untrusted text from doctors' spreadsheets.

Text is stored as plain text and escaped when rendered. Here we only normalize it and
refuse characters that have no business in a question: control characters and bidi
*override* marks, which can make text display differently from what it contains.
Bidi marks and isolates (LRM, RLM, LRI...) stay allowed: mixed Arabic/English needs them.
"""

import unicodedata

ALLOWED_CONTROL = frozenset("\n\t")
FORBIDDEN_BIDI = frozenset("‪‫‭‮")  # LRE, RLE, LRO, RLO embeddings/overrides


class TextError(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


TOO_LONG = "too_long"
FORBIDDEN = "forbidden_character"


def clean_text(value: str, max_chars: int) -> str:
    """NFC-normalize, normalize newlines, strip; raise TextError if too long or unsafe."""
    text = unicodedata.normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n").strip()
    for ch in text:
        if ch in FORBIDDEN_BIDI or (unicodedata.category(ch) == "Cc" and ch not in ALLOWED_CONTROL):
            raise TextError(FORBIDDEN, f"contains a forbidden character U+{ord(ch):04X}")
    if len(text) > max_chars:
        raise TextError(TOO_LONG, f"is {len(text)} characters; the limit is {max_chars}")
    return text
