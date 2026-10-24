"""Excel template generation: one sheet per chosen question type, plus instructions.

The same writer produces the blank template, an existing bank exported for editing,
and the "rejected rows" file (with an extra Errors column).
"""

import io
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from exam_core.enums import QuestionType
from exam_core.questions.registry import REGISTRY, AuthoredQuestion
from exam_core.spreadsheet.examples import EXAMPLE_PREFIX, EXAMPLES, EXPLANATION_HEADER
from exam_core.spreadsheet.spec import (
    COL_CHAPTER,
    COL_DIFFICULTY,
    COL_DIR,
    COL_ID,
    COL_IMAGE,
    COL_POINTS,
    SheetSpec,
)

TEMPLATE_FORMAT_VERSION = 1
META_SHEET = "_meta"
INSTRUCTIONS_SHEET = "Instructions"
ERRORS_HEADER = "Errors"
META_FORMAT_VERSION = "format_version"
META_SUBJECT = "subject"
META_TYPES = "types"
VALIDATION_ROWS = 1000

_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
_REQUIRED_FILL = PatternFill("solid", fgColor="9C2B2B")
_WRAP = Alignment(wrap_text=True, vertical="top")
_EXAMPLE_FILL = PatternFill("solid", fgColor="475569")

INSTRUCTIONS = [
    "How to fill this template / طريقة ملء القالب",
    "",
    "1. Fill one row per question on each sheet. Do not rename sheets or headers.",
    "   املأ صفاً واحداً لكل سؤال، ولا تغيّر أسماء الأوراق أو العناوين.",
    "2. Red headers are required. Use the dropdowns where they exist.",
    "   العناوين الحمراء إلزامية. استخدم القوائم المنسدلة.",
    "3. Leave the ID column empty for new questions. Do not edit IDs of exported questions.",
    "   اترك عمود ID فارغاً للأسئلة الجديدة، ولا تعدّل المعرّفات الموجودة.",
    "4. Pictures: put PNG, JPG or WebP files in one zip and write the file name in 'Image file'.",
    "   الصور: ضع ملفات PNG أو JPG أو WebP في ملف zip واكتب اسم الملف في عمود Image file.",
    "5. Direction: rtl for Arabic, ltr for English, auto to detect from the text.",
    "   الاتجاه: rtl للعربية، ltr للإنجليزية، auto للتحديد التلقائي.",
    "6. Upload this .xlsx file (not CSV). You get one report listing every problem.",
    "   ارفع ملف ‎.xlsx‎ (وليس CSV). ستحصل على تقرير واحد بكل الأخطاء.",
    "7. The grey 'Example ...' sheets show 10 filled rows each, with what every row shows.",
    "   They are never uploaded: copy a row to the real sheet and change it if that helps.",
    "   الأوراق الرمادية 'Example ...' فيها 10 صفوف مملوءة مع شرح كل صف. لا تُرفع أبدًا:",
    "   انسخ صفًا إلى الورقة الحقيقية وعدّله إن أردت.",
    "",
    "Examples (do not fill questions on this sheet):",
]


def _set(cell: Any, value: Any) -> None:
    """Write a value; strings always stay text, so '=...' can never become a formula."""
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"


def _common_row(authored: AuthoredQuestion, image_name: str | None) -> dict[str, Any]:
    q = authored.question
    return {
        COL_ID: q.id,
        COL_CHAPTER: q.chapter,
        COL_DIFFICULTY: q.difficulty.value,
        COL_POINTS: q.points,
        COL_DIR: q.dir.value,
        COL_IMAGE: image_name,
    }


def question_to_row(authored: AuthoredQuestion, image_name: str | None = None) -> dict[str, Any]:
    spec = REGISTRY[authored.question.type]
    return {**_common_row(authored, image_name), **spec.to_row(authored.question, authored.key)}


def write_sheet(
    ws: Worksheet,
    spec: SheetSpec,
    chapters: Sequence[int],
    rows: Iterable[dict[str, Any]] = (),
    errors: Sequence[str] | None = None,
) -> None:
    for col_index, column in enumerate(spec.columns, start=1):
        cell = ws.cell(row=1, column=col_index)
        _set(cell, column.header)
        cell.font = _HEADER_FONT
        cell.fill = _REQUIRED_FILL if column.required else _HEADER_FILL
        if column.help:
            cell.comment = Comment(column.help, "Lab Exam System")
        letter = get_column_letter(col_index)
        ws.column_dimensions[letter].width = column.width

        choices = column.choices
        if column.key == COL_CHAPTER and chapters:
            choices = tuple(str(c) for c in chapters)
        if choices:
            dv = DataValidation(
                type="list",
                formula1='"' + ",".join(choices) + '"',
                allow_blank=True,
                showErrorMessage=True,
                errorStyle="stop" if column.strict_choices else "warning",
                error=f"Choose one of: {', '.join(choices)}",
            )
            dv.add(f"{letter}2:{letter}{VALIDATION_ROWS + 1}")
            ws.add_data_validation(dv)

    if errors is not None:
        cell = ws.cell(row=1, column=len(spec.columns) + 1)
        _set(cell, ERRORS_HEADER)
        cell.font = _HEADER_FONT
        cell.fill = _REQUIRED_FILL
        ws.column_dimensions[get_column_letter(len(spec.columns) + 1)].width = 60

    for row_index, row in enumerate(rows, start=2):
        for col_index, column in enumerate(spec.columns, start=1):
            value = row.get(column.key)
            if value is not None:
                cell = ws.cell(row=row_index, column=col_index)
                _set(cell, value)
                cell.alignment = _WRAP
        if errors is not None:
            cell = ws.cell(row=row_index, column=len(spec.columns) + 1)
            _set(cell, errors[row_index - 2])
            cell.alignment = _WRAP
    ws.freeze_panes = "A2"


def _write_meta(wb: Workbook, subject: str, types: Sequence[QuestionType]) -> None:
    ws = wb.create_sheet(META_SHEET)
    for row, (key, value) in enumerate(
        [
            (META_FORMAT_VERSION, TEMPLATE_FORMAT_VERSION),
            (META_SUBJECT, subject),
            (META_TYPES, ",".join(t.value for t in types)),
            ("generated_at", datetime.now(UTC).isoformat()),
        ],
        start=1,
    ):
        _set(ws.cell(row=row, column=1), key)
        _set(ws.cell(row=row, column=2), value)
    ws.sheet_state = "hidden"


def _write_instructions(wb: Workbook, types: Sequence[QuestionType]) -> None:
    ws = wb.active
    if ws is None:
        raise RuntimeError("a new workbook always has an active sheet")
    ws.title = INSTRUCTIONS_SHEET
    ws.column_dimensions["A"].width = 100
    row = 1
    for line in INSTRUCTIONS:
        _set(ws.cell(row=row, column=1), line)
        row += 1
    ws.cell(row=1, column=1).font = Font(bold=True, size=14)
    for qtype in types:
        spec = REGISTRY[qtype].sheet
        row += 1
        title = ws.cell(row=row, column=1)
        _set(title, f"Sheet '{spec.title}'")
        title.font = Font(bold=True)
        row += 1
        for column in spec.columns:
            required = " (required)" if column.required else ""
            example = spec.example.get(column.key)
            shown = f"   e.g. {example}" if example is not None else ""
            _set(ws.cell(row=row, column=1), f"  {column.header}{required}: {column.help}{shown}")
            row += 1


def build_template(
    subject: str,
    types: Sequence[QuestionType],
    chapters: Sequence[int],
    existing: Sequence[tuple[AuthoredQuestion, str | None]] = (),
    include_ids: bool = True,
) -> bytes:
    """A template for exactly `types`, optionally pre-filled with an existing bank to edit.

    `existing` pairs each question with its image file name. Without IDs the rows upload
    as new questions (used for sample data).
    """
    if not types:
        raise ValueError("choose at least one question type")
    ordered = [t for t in QuestionType if t in set(types)]
    wb = Workbook()
    _write_instructions(wb, ordered)
    for qtype in ordered:
        rows = [
            question_to_row(authored, image_name)
            for authored, image_name in existing
            if authored.question.type is qtype
        ]
        if not include_ids:
            rows = [{**row, COL_ID: None} for row in rows]
        write_sheet(
            wb.create_sheet(REGISTRY[qtype].sheet.title), REGISTRY[qtype].sheet, chapters, rows
        )
    for qtype in ordered:
        _write_examples(wb, qtype, chapters)
    _write_meta(wb, subject, ordered)
    return save(wb)


def _write_examples(wb: Workbook, qtype: QuestionType, chapters: Sequence[int]) -> None:
    """A grey "Example ..." sheet: 10 filled rows and what each one shows. Never imported."""
    spec = REGISTRY[qtype].sheet
    ws = wb.create_sheet(f"{EXAMPLE_PREFIX}{spec.title}")
    ws.sheet_properties.tabColor = "94A3B8"
    own = list(chapters) or [1, 2, 3]
    rows = [
        {**row, COL_CHAPTER: own[(row[COL_CHAPTER] - 1) % len(own)]} for row, _ in EXAMPLES[qtype]
    ]
    write_sheet(ws, spec, chapters, rows)
    column = len(spec.columns) + 1
    header = ws.cell(row=1, column=column)
    _set(header, EXPLANATION_HEADER)
    header.font = _HEADER_FONT
    header.fill = _EXAMPLE_FILL
    ws.column_dimensions[get_column_letter(column)].width = 60
    for row_index, (_, explanation) in enumerate(EXAMPLES[qtype], start=2):
        cell = ws.cell(row=row_index, column=column)
        _set(cell, explanation)
        cell.alignment = _WRAP
    ws.freeze_panes = "A2"


def build_rejected_workbook(
    subject: str,
    chapters: Sequence[int],
    rejected: dict[QuestionType, list[tuple[dict[str, Any], str]]],
) -> bytes:
    """Rejected rows as typed, each with its problems in an Errors column, ready to fix."""
    types = [t for t in QuestionType if rejected.get(t)]
    wb = Workbook()
    _write_instructions(wb, types)
    for qtype in types:
        rows = rejected[qtype]
        write_sheet(
            wb.create_sheet(REGISTRY[qtype].sheet.title),
            REGISTRY[qtype].sheet,
            chapters,
            [values for values, _ in rows],
            errors=[message for _, message in rows],
        )
    _write_meta(wb, subject, types)
    return save(wb)


def save(wb: Workbook) -> bytes:
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
