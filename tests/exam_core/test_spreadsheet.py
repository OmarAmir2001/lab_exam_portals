import io
import zipfile
from typing import Any

import pytest
from exam_core.enums import IssueCode, IssueSeverity, QuestionType, TextDirection
from exam_core.limits import ImportLimits
from exam_core.questions import materialize
from exam_core.questions.registry import REGISTRY
from exam_core.spreadsheet.parser import parse_question_file
from exam_core.spreadsheet.template import (
    ERRORS_HEADER,
    INSTRUCTIONS_SHEET,
    META_SHEET,
    build_template,
)
from openpyxl import load_workbook

from tests.exam_core.factories import mcq
from tests.exam_core.test_images import image_bytes, make_zip

SUBJECT = "CS101"
CHAPTERS = (1, 2, 3)
LIMITS = ImportLimits()
ALL_TYPES = list(QuestionType)


def fill(template: bytes, rows: dict[QuestionType, list[dict[str, Any]]]) -> bytes:
    """Type rows into a template by column key, like a doctor would."""
    wb = load_workbook(io.BytesIO(template))
    for qtype, items in rows.items():
        spec = REGISTRY[qtype].sheet
        ws = wb[spec.title]
        keys = [c.key for c in spec.columns]
        for r, item in enumerate(items, start=2):
            for key, value in item.items():
                ws.cell(row=r, column=keys.index(key) + 1, value=value)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def parse(data: bytes, images: bytes | None = None, limits: ImportLimits = LIMITS):
    return parse_question_file(
        data, subject=SUBJECT, chapters=CHAPTERS, limits=limits, images_zip=images
    )


def blank(types=ALL_TYPES) -> bytes:
    """A template without its example rows, so tests fill rows 2+ from scratch."""
    return build_template(SUBJECT, types, CHAPTERS, examples=False)


GOOD_MCQ = {
    "chapter": 1,
    "difficulty": "easy",
    "question": "2 + 2 = ?",
    "option_a": "3",
    "option_b": "4",
    "option_c": "5",
    "correct": "B",
}
GOOD_TF = {
    "chapter": "٢",
    "difficulty": "Medium",
    "statement": "الأرض كروية",
    "correct": "صح",
    "dir": "rtl",
}
GOOD_WB = {
    "chapter": 3,
    "difficulty": "hard",
    "sentence": "A [1] repeats; a [2] stores.",
    "blank_1": "loop",
    "blank_2": "variable",
    "extra_words": "index; compiler",
}


def issue_at(result, sheet: str, row: int, column: str | None = None):
    return [
        i
        for i in result.issues
        if i.sheet == sheet and i.row == row and (column is None or i.column == column)
    ]


# ---- template -----------------------------------------------------------------------------


def test_template_has_only_chosen_types_instructions_and_hidden_meta() -> None:
    wb = load_workbook(io.BytesIO(blank([QuestionType.MCQ, QuestionType.WORD_BANK])))
    assert wb.sheetnames == [
        INSTRUCTIONS_SHEET,
        "MCQ",
        "Word bank",
        META_SHEET,
    ]
    assert wb[META_SHEET].sheet_state == "hidden"
    mcq_sheet = wb["MCQ"]
    headers = [c.value for c in mcq_sheet[1]]
    assert headers[:4] == ["ID", "Chapter", "Difficulty", "Question"]
    lists = [dv.formula1 for dv in mcq_sheet.data_validations.dataValidation]
    assert '"1,2,3"' in lists and '"easy,medium,hard"' in lists
    with pytest.raises(ValueError):
        build_template(SUBJECT, [], CHAPTERS)


# ---- happy path ---------------------------------------------------------------------------


def test_every_type_parses_from_a_spreadsheet() -> None:
    data = fill(
        blank(),
        {
            QuestionType.MCQ: [GOOD_MCQ],
            QuestionType.TRUE_FALSE: [GOOD_TF],
            QuestionType.WORD_BANK: [GOOD_WB],
        },
    )
    result = parse(data)
    assert result.errors == [] and result.rejected_file is None
    drafts = {row.draft.type: row.draft for row in result.accepted}
    assert drafts[QuestionType.MCQ].options == ("3", "4", "5")
    assert drafts[QuestionType.MCQ].correct == (1,)
    assert drafts[QuestionType.TRUE_FALSE].correct is True
    assert drafts[QuestionType.TRUE_FALSE].chapter == 2  # Arabic-Indic digit
    assert drafts[QuestionType.TRUE_FALSE].dir is TextDirection.RTL
    assert drafts[QuestionType.WORD_BANK].extra_words == ("index", "compiler")
    for row in result.accepted:  # every draft becomes a valid stored question
        materialize(row.draft, question_id=f"q{row.row}", version=1, subject=SUBJECT)


def test_question_text_starting_with_equals_stays_text() -> None:
    authored = materialize(
        REGISTRY[QuestionType.MCQ].draft_model(
            chapter=1,
            difficulty="easy",
            text="=SUM(A1:A9) is what?",
            options=("a", "b"),
            correct=(0,),
        ),
        question_id="q1",
        version=1,
        subject=SUBJECT,
    )
    exported = build_template(SUBJECT, [QuestionType.MCQ], CHAPTERS, existing=[(authored, None)])
    cell = load_workbook(io.BytesIO(exported))["MCQ"]["D2"]
    assert cell.data_type == "s"
    assert parse(exported).accepted[0].draft.text == "=SUM(A1:A9) is what?"


def test_exported_bank_reimports_as_the_same_questions() -> None:
    originals = [mcq(correct=(0, 2), selection="multiple", scoring="per_item"), mcq()]
    originals[1] = originals[1].model_copy(
        update={
            "question": originals[1].question.model_copy(update={"id": "q-other"}),
            "key": originals[1].key.model_copy(update={"question_id": "q-other"}),
        }
    )
    exported = build_template(SUBJECT, ALL_TYPES, CHAPTERS, existing=[(a, None) for a in originals])
    result = parse(exported)
    assert result.errors == []
    by_id = {row.draft.id: row.draft for row in result.accepted}
    for authored in originals:
        draft = by_id[authored.question.id]
        assert draft.options == tuple(o.text for o in authored.question.options)
        assert draft.selection is authored.question.selection
        assert draft.scoring is authored.question.scoring


def test_images_are_matched_by_name_and_unused_ones_warned() -> None:
    images = make_zip({"tree.png": image_bytes("PNG"), "spare.png": image_bytes("PNG")})
    rows = {
        QuestionType.MCQ: [
            {**GOOD_MCQ, "image": "Tree.PNG"},
            {**GOOD_MCQ, "question": "Q2", "image": "missing.png"},
        ]
    }
    result = parse(fill(blank(), rows), images)
    assert [r.draft.image_name for r in result.accepted] == ["Tree.PNG"]
    missing = issue_at(result, "MCQ", 3, "Image file")
    assert [i.code for i in missing] == [IssueCode.IMAGE_MISSING]
    assert any(i.code is IssueCode.IMAGE_UNUSED and "spare.png" in i.message for i in result.issues)


# ---- the error report ---------------------------------------------------------------------


def test_report_lists_every_problem_and_lets_valid_rows_through() -> None:
    bad_mcq = [
        GOOD_MCQ,  # row 2 ok
        {**GOOD_MCQ, "question": None},  # 3
        {**GOOD_MCQ, "option_b": None, "option_c": "x"},  # 4 gap
        {**GOOD_MCQ, "option_c": "4"},  # 5 duplicate
        {**GOOD_MCQ, "correct": "D"},  # 6 empty option
        {**GOOD_MCQ, "correct": "A,C"},  # 7 several on single
        {**GOOD_MCQ, "scoring": "per_item"},  # 8
        {**GOOD_MCQ, "chapter": 9, "difficulty": "trivial", "points": 0},  # 9 three problems
        {**GOOD_MCQ, "question": "spoof ‮ txet"},  # 10
    ]
    bad_tf = [{**GOOD_TF, "correct": "maybe"}]  # row 2
    bad_wb = [
        {**GOOD_WB, "blank_3": "extra"},  # 2 no [3]
        {**GOOD_WB, "sentence": "[1] and [3]"},  # 3 gap
        {**GOOD_WB, "blank_2": "loop"},  # 4 reuse
        {**GOOD_WB, "extra_words": "loop"},  # 5 extra = right
        {**GOOD_WB, "extra_words": None},  # 6 ok + warning
    ]
    result = parse(
        fill(
            blank(),
            {
                QuestionType.MCQ: bad_mcq,
                QuestionType.TRUE_FALSE: bad_tf,
                QuestionType.WORD_BANK: bad_wb,
            },
        )
    )

    assert sorted((r.sheet, r.row) for r in result.accepted) == [("MCQ", 2), ("Word bank", 6)]
    expected = [
        ("MCQ", 3, "Question", IssueCode.REQUIRED),
        ("MCQ", 4, "Option B", IssueCode.REQUIRED),
        ("MCQ", 5, "Option C", IssueCode.DUPLICATE),
        ("MCQ", 6, "Correct", IssueCode.BAD_REFERENCE),
        ("MCQ", 7, "Correct", IssueCode.INVALID_VALUE),
        ("MCQ", 8, "Scoring", IssueCode.INVALID_VALUE),
        ("MCQ", 9, "Chapter", IssueCode.INVALID_VALUE),
        ("MCQ", 9, "Difficulty", IssueCode.INVALID_VALUE),
        ("MCQ", 9, "Points", IssueCode.INVALID_VALUE),
        ("MCQ", 10, "Question", IssueCode.FORBIDDEN_CHARACTER),
        ("True-False", 2, "Correct", IssueCode.INVALID_VALUE),
        ("Word bank", 2, "Word for [3]", IssueCode.BAD_REFERENCE),
        ("Word bank", 3, "Sentence", IssueCode.INVALID_VALUE),
        ("Word bank", 4, "Allow reuse", IssueCode.INVALID_VALUE),
        ("Word bank", 5, "Extra wrong words", IssueCode.DUPLICATE),
    ]
    found = {(i.sheet, i.row, i.column, i.code) for i in result.errors}
    for item in expected:
        assert item in found, item
    assert len(result.errors) == len(expected)
    warning = issue_at(result, "Word bank", 6, "Extra wrong words")
    assert [(w.severity, w.code) for w in warning] == [
        (IssueSeverity.WARNING, IssueCode.NO_EXTRA_WORDS)
    ]
    chapter_issue = issue_at(result, "MCQ", 9, "Chapter")[0]
    assert chapter_issue.column_letter == "B" and "1, 2, 3" in chapter_issue.message


def test_rejected_rows_come_back_in_a_fixable_workbook() -> None:
    rows = {QuestionType.MCQ: [GOOD_MCQ, {**GOOD_MCQ, "question": None, "correct": "Z"}]}
    result = parse(fill(blank(), rows))
    assert result.rejected_file is not None
    wb = load_workbook(io.BytesIO(result.rejected_file))
    ws = wb["MCQ"]
    headers = [c.value for c in ws[1]]
    assert headers[-1] == ERRORS_HEADER and ws.max_row == 2
    errors = ws.cell(row=2, column=len(headers)).value
    assert "Question: is required" in errors and "Correct:" in errors
    assert ws.cell(row=2, column=headers.index("Option B") + 1).value == "4"
    # the fixed file uploads cleanly once the problems are corrected
    ws.cell(row=2, column=headers.index("Question") + 1, value="Fixed?")
    ws.cell(row=2, column=headers.index("Correct") + 1, value="A")
    ws.delete_cols(len(headers))
    buffer = io.BytesIO()
    wb.save(buffer)
    assert parse(buffer.getvalue()).errors == []


def test_duplicate_ids_in_one_upload() -> None:
    rows = {
        QuestionType.MCQ: [
            {**GOOD_MCQ, "id": "q-1"},
            {**GOOD_MCQ, "id": "q-1"},
            {**GOOD_MCQ, "id": "bad id!"},
        ]
    }
    result = parse(fill(blank(), rows))
    assert [i.code for i in issue_at(result, "MCQ", 3, "ID")] == [IssueCode.DUPLICATE]
    assert [i.code for i in issue_at(result, "MCQ", 4, "ID")] == [IssueCode.INVALID_VALUE]


# ---- whole-file problems ------------------------------------------------------------------


def _codes(result) -> list[IssueCode]:
    return [i.code for i in result.issues]


def test_file_level_rejections() -> None:
    assert _codes(parse(b"not a zip")) == [IssueCode.FILE_NOT_XLSX]
    assert _codes(parse(blank(), limits=ImportLimits(xlsx_max_bytes=100))) == [
        IssueCode.FILE_TOO_LARGE
    ]
    other = build_template("IS201", ALL_TYPES, CHAPTERS)
    assert _codes(parse(other)) == [IssueCode.TEMPLATE_MISMATCH]
    assert _codes(parse(blank())) == [IssueCode.NO_QUESTIONS]


def test_macro_workbooks_are_refused() -> None:
    source = zipfile.ZipFile(io.BytesIO(blank()))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as out:
        for item in source.infolist():
            out.writestr(item, source.read(item))
        out.writestr("xl/vbaProject.bin", b"\x00" * 16)
    assert _codes(parse(buffer.getvalue())) == [IssueCode.FILE_HAS_MACROS]


def test_workbook_not_from_our_template() -> None:
    wb = load_workbook(io.BytesIO(blank()))
    del wb[META_SHEET]
    buffer = io.BytesIO()
    wb.save(buffer)
    assert _codes(parse(buffer.getvalue())) == [IssueCode.TEMPLATE_MISMATCH]


def test_renamed_header_unknown_sheet_and_row_limit() -> None:
    wb = load_workbook(
        io.BytesIO(
            fill(blank(), {QuestionType.TRUE_FALSE: [GOOD_TF] * 3, QuestionType.MCQ: [GOOD_MCQ]})
        )
    )
    wb["MCQ"]["D1"] = "My question"
    wb.create_sheet("Notes")
    buffer = io.BytesIO()
    wb.save(buffer)
    result = parse(buffer.getvalue(), limits=ImportLimits(max_rows_per_sheet=2))
    codes = {(i.sheet, i.code) for i in result.issues}
    assert ("MCQ", IssueCode.MISSING_COLUMN) in codes
    assert ("Notes", IssueCode.UNKNOWN_SHEET) in codes
    assert ("True-False", IssueCode.TOO_MANY_ROWS) in codes
    assert len(result.accepted) == 2


def test_a_blank_template_comes_with_ten_explained_examples_in_each_sheet() -> None:
    from exam_core.spreadsheet.examples import EXAMPLES

    template = build_template(SUBJECT, ALL_TYPES, CHAPTERS)
    wb = load_workbook(io.BytesIO(template))
    assert not [n for n in wb.sheetnames if n.startswith("Example")]  # in the real sheets
    for qtype in ALL_TYPES:
        ws = wb[REGISTRY[qtype].sheet.title]
        rows = [r for r in ws.iter_rows(min_row=2, values_only=True) if any(r)]
        assert len(rows) == 10 == len(EXAMPLES[qtype])
        assert all(
            ws.cell(row=n, column=1).comment.text.startswith("EXAMPLE:") for n in range(2, 12)
        )


def test_unchanged_examples_are_refused_and_changed_ones_import() -> None:
    from exam_core.spreadsheet.examples import EXAMPLE_IMAGE, EXAMPLES, TEXT_COLUMN

    images = make_zip({EXAMPLE_IMAGE: image_bytes("PNG")})
    template = build_template(SUBJECT, ALL_TYPES, CHAPTERS)
    result = parse(template, images)  # uploaded without touching the examples
    assert not result.accepted
    assert _codes(result).count(IssueCode.EXAMPLE_ROW) == 30
    assert "template's example" in result.errors[0].message

    edited = {  # the doctor writes their own text over each example: every row is valid
        qtype: [
            {**row, TEXT_COLUMN[qtype]: "Mine: " + row[TEXT_COLUMN[qtype]]}
            for row, _ in EXAMPLES[qtype]
        ]
        for qtype in ALL_TYPES
    }
    result = parse(fill(blank(), edited), images)
    assert not result.errors, [i.message for i in result.errors]
    assert len(result.accepted) == 30


def test_a_real_question_that_matches_an_example_only_in_part_is_accepted() -> None:
    from exam_core.spreadsheet.examples import EXAMPLES

    example, _ = EXAMPLES[QuestionType.MCQ][0]  # same question text, the doctor's own options
    mine = {**example, "option_d": "define"}
    result = parse(fill(blank([QuestionType.MCQ]), {QuestionType.MCQ: [mine]}))
    assert not result.errors and len(result.accepted) == 1
