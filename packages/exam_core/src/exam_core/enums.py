from enum import StrEnum


class QuestionType(StrEnum):
    MCQ = "mcq"
    TRUE_FALSE = "true_false"
    WORD_BANK = "word_bank"


class Difficulty(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class TextDirection(StrEnum):
    LTR = "ltr"
    RTL = "rtl"
    AUTO = "auto"


class McqSelection(StrEnum):
    SINGLE = "single"
    MULTIPLE = "multiple"


class McqScoring(StrEnum):
    ALL_OR_NOTHING = "all_or_nothing"
    PER_ITEM = "per_item"


class WordBankScoring(StrEnum):
    PER_BLANK = "per_blank"
    ALL_OR_NOTHING = "all_or_nothing"


class GradeStatus(StrEnum):
    CORRECT = "correct"
    PARTIAL = "partial"
    INCORRECT = "incorrect"
    UNANSWERED = "unanswered"
    INVALID = "invalid"  # answer refers to options/words the question doesn't have


class ImageMediaType(StrEnum):
    PNG = "image/png"
    JPEG = "image/jpeg"
    WEBP = "image/webp"


class IssueSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class IssueCode(StrEnum):
    """Stable codes for import problems; the UI maps codes to messages."""

    FILE_TOO_LARGE = "file_too_large"
    FILE_NOT_XLSX = "file_not_xlsx"
    FILE_HAS_MACROS = "file_has_macros"
    FILE_UNREADABLE = "file_unreadable"
    TEMPLATE_MISMATCH = "template_mismatch"
    UNKNOWN_SHEET = "unknown_sheet"
    MISSING_COLUMN = "missing_column"
    TOO_MANY_ROWS = "too_many_rows"
    REQUIRED = "required"
    INVALID_VALUE = "invalid_value"
    TEXT_TOO_LONG = "text_too_long"
    FORBIDDEN_CHARACTER = "forbidden_character"
    DUPLICATE = "duplicate"
    BAD_REFERENCE = "bad_reference"
    IMAGE_MISSING = "image_missing"
    ZIP_INVALID = "zip_invalid"
    ZIP_UNSAFE_ENTRY = "zip_unsafe_entry"
    ZIP_TOO_LARGE = "zip_too_large"
    IMAGE_INVALID = "image_invalid"
    IMAGE_TYPE_NOT_ALLOWED = "image_type_not_allowed"
    IMAGE_TOO_LARGE = "image_too_large"
    IMAGE_UNUSED = "image_unused"
    NO_EXTRA_WORDS = "no_extra_words"
    NO_QUESTIONS = "no_questions"
    EXAMPLE_ROW = "example_row"  # a template example left unchanged
