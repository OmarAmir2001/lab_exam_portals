"""Parse an uploaded question spreadsheet (and its images zip) into drafts and one report.

Every problem is reported at once as sheet / row / column / message. Valid rows go
through; rejected rows come back as a workbook to fix. Nothing in the file is trusted:
size, zip structure, macros, sheet names, headers, row counts and every cell are checked.
"""

import io
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from pydantic import ValidationError

from exam_core.enums import IssueCode, IssueSeverity, QuestionType
from exam_core.images import ImageSet, read_images_zip
from exam_core.limits import ImportLimits
from exam_core.questions.base import DraftBase
from exam_core.questions.registry import REGISTRY, QuestionTypeSpec
from exam_core.report import Issue
from exam_core.spreadsheet.examples import EXAMPLE_PREFIX, is_example_row
from exam_core.spreadsheet.rows import FieldProblem, RowReader
from exam_core.spreadsheet.spec import COL_ID, COL_IMAGE, SheetSpec
from exam_core.spreadsheet.template import (
    INSTRUCTIONS_SHEET,
    META_FORMAT_VERSION,
    META_SHEET,
    META_SUBJECT,
    TEMPLATE_FORMAT_VERSION,
    build_rejected_workbook,
)

_MACRO_MARKERS = ("vbaproject.bin", "macroenabled")


@dataclass(frozen=True)
class ParsedRow:
    sheet: str
    row: int
    draft: DraftBase


@dataclass
class ImportResult:
    accepted: list[ParsedRow] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    rejected_file: bytes | None = None
    images: ImageSet = field(default_factory=ImageSet)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is IssueSeverity.ERROR]


def _file_issue(code: IssueCode, message: str) -> Issue:
    return Issue(severity=IssueSeverity.ERROR, code=code, message=message)


def check_xlsx_container(data: bytes, limits: ImportLimits) -> Issue | None:
    """Before opening any uploaded .xlsx: size, a real workbook, no macros, bounded unpacked size
    (an .xlsx is a zip, so a small file can unpack to gigabytes)."""
    if len(data) > limits.xlsx_max_bytes:
        return _file_issue(
            IssueCode.FILE_TOO_LARGE, f"the file is over {limits.xlsx_max_bytes} bytes"
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            names = [i.filename.lower() for i in infos]
            if "[content_types].xml" not in names or not any(n.startswith("xl/") for n in names):
                return _file_issue(
                    IssueCode.FILE_NOT_XLSX, "the file is not an Excel .xlsx workbook"
                )
            content_types = archive.read("[Content_Types].xml").lower()
    except (zipfile.BadZipFile, KeyError):
        return _file_issue(IssueCode.FILE_NOT_XLSX, "the file is not an Excel .xlsx workbook")
    if any(m in n for n in names for m in _MACRO_MARKERS) or b"macroenabled" in content_types:
        return _file_issue(IssueCode.FILE_HAS_MACROS, "files with macros are not accepted")
    if sum(i.file_size for i in infos) > limits.xlsx_max_uncompressed_bytes:
        return _file_issue(IssueCode.FILE_TOO_LARGE, "the workbook is too large when unpacked")
    return None


def parse_question_file(
    xlsx: bytes,
    *,
    subject: str,
    chapters: Sequence[int],
    limits: ImportLimits,
    images_zip: bytes | None = None,
) -> ImportResult:
    result = ImportResult()
    if images_zip is not None:
        result.images = read_images_zip(images_zip, limits)
        result.issues.extend(result.images.issues)

    problem = check_xlsx_container(xlsx, limits)
    if problem:
        result.issues.append(problem)
        return result
    try:
        wb = load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    except Exception:  # openpyxl raises many types for a corrupt file; the boundary catches all
        result.issues.append(
            _file_issue(IssueCode.FILE_UNREADABLE, "the workbook could not be read")
        )
        return result

    try:
        mismatch = _check_meta(wb, subject)
        if mismatch:
            result.issues.append(mismatch)
            return result
        specs_by_title = {s.sheet.title: s for s in REGISTRY.values()}
        rejected: dict[QuestionType, list[tuple[dict[str, Any], str]]] = {}
        seen_ids: dict[str, str] = {}
        used_images: set[str] = set()
        for ws in wb.worksheets:
            if ws.title in (INSTRUCTIONS_SHEET, META_SHEET) or ws.title.startswith(EXAMPLE_PREFIX):
                continue  # help, metadata and the filled examples are never questions
            spec = specs_by_title.get(ws.title)
            if spec is None:
                result.issues.append(
                    Issue(
                        severity=IssueSeverity.WARNING,
                        code=IssueCode.UNKNOWN_SHEET,
                        sheet=ws.title,
                        message="this sheet is not a question sheet and was ignored",
                    )
                )
                continue
            _parse_sheet(
                ws,
                spec,
                chapters,
                limits,
                result,
                rejected.setdefault(spec.type, []),
                seen_ids,
                used_images,
            )
    finally:
        wb.close()

    for key, image in result.images.images.items():
        if key not in used_images:
            result.issues.append(
                Issue(
                    severity=IssueSeverity.WARNING,
                    code=IssueCode.IMAGE_UNUSED,
                    message=f"{image.name}: no question uses this picture",
                )
            )
    if any(rejected.values()):
        result.rejected_file = build_rejected_workbook(subject, chapters, rejected)
    if not result.accepted and not result.errors:
        result.issues.append(_file_issue(IssueCode.NO_QUESTIONS, "the file has no questions"))
    return result


def _check_meta(wb: Any, subject: str) -> Issue | None:
    if META_SHEET not in wb.sheetnames:
        return _file_issue(
            IssueCode.TEMPLATE_MISMATCH,
            "this file was not made from our template; download it again",
        )
    meta = {
        str(row[0]): row[1]
        for row in wb[META_SHEET].iter_rows(min_row=1, max_row=20, max_col=2, values_only=True)
        if row and row[0] is not None
    }
    if str(meta.get(META_FORMAT_VERSION)) != str(TEMPLATE_FORMAT_VERSION):
        return _file_issue(
            IssueCode.TEMPLATE_MISMATCH,
            "this template is from an older version; download a new one",
        )
    if meta.get(META_SUBJECT) != subject:
        return _file_issue(
            IssueCode.TEMPLATE_MISMATCH,
            f"this template is for subject {meta.get(META_SUBJECT)!r}, not {subject!r}",
        )
    return None


def _parse_sheet(
    ws: Any,
    spec: QuestionTypeSpec,
    chapters: Sequence[int],
    limits: ImportLimits,
    result: ImportResult,
    rejected: list[tuple[dict[str, Any], str]],
    seen_ids: dict[str, str],
    used_images: set[str],
) -> None:
    sheet = spec.sheet
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None) or ()
    columns = _map_headers(header, sheet)
    missing = [c.header for c in sheet.columns if c.key not in columns.values()]
    if missing:
        result.issues.append(
            Issue(
                severity=IssueSeverity.ERROR,
                code=IssueCode.MISSING_COLUMN,
                sheet=sheet.title,
                row=1,
                message=f"missing columns: {', '.join(missing)}; do not rename or delete headers",
            )
        )
        return

    allowed_chapters = frozenset(chapters) if chapters else None
    data_rows = 0
    for row_number, cells in enumerate(rows, start=2):
        values = {key: cells[i] for i, key in columns.items() if i < len(cells)}
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in values.values()):
            continue
        data_rows += 1
        if data_rows > limits.max_rows_per_sheet:
            result.issues.append(
                Issue(
                    severity=IssueSeverity.ERROR,
                    code=IssueCode.TOO_MANY_ROWS,
                    sheet=sheet.title,
                    row=row_number,
                    message=(
                        f"more than {limits.max_rows_per_sheet} questions; the rest were not read"
                    ),
                )
            )
            return

        if is_example_row(spec.type, values):
            result.issues.append(
                Issue(
                    severity=IssueSeverity.ERROR,
                    code=IssueCode.EXAMPLE_ROW,
                    sheet=sheet.title,
                    row=row_number,
                    message="this is the template's example: write your own question over it, "
                    "or delete the row",
                )
            )
            continue

        reader = RowReader(values, limits, allowed_chapters)
        draft = parse_draft_safely(spec, reader)
        problems = list(reader.problems)
        if draft is not None:
            if draft.id is not None:
                if draft.id in seen_ids:
                    problems.append(
                        FieldProblem(
                            COL_ID, IssueCode.DUPLICATE, f"same ID as {seen_ids[draft.id]}"
                        )
                    )
                else:
                    seen_ids[draft.id] = f"{sheet.title} row {row_number}"
            if draft.image_name is not None:
                image = result.images.get(draft.image_name)
                if image is None:
                    problems.append(
                        FieldProblem(
                            COL_IMAGE,
                            IssueCode.IMAGE_MISSING,
                            "no valid picture with this name in the zip",
                        )
                    )
                else:
                    used_images.add(draft.image_name.casefold())
        result.issues.extend(
            _to_issues(reader.warnings, sheet, columns, row_number, IssueSeverity.WARNING)
        )
        if problems or draft is None:
            if not problems:
                problems.append(FieldProblem("", IssueCode.INVALID_VALUE, "the row is not valid"))
            result.issues.extend(
                _to_issues(problems, sheet, columns, row_number, IssueSeverity.ERROR)
            )
            rejected.append((values, "; ".join(_describe(p, sheet) for p in problems)))
        else:
            result.accepted.append(ParsedRow(sheet=sheet.title, row=row_number, draft=draft))


def _map_headers(header: Sequence[Any], sheet: SheetSpec) -> dict[int, str]:
    by_header = {h.casefold(): key for h, key in sheet.headers.items()}
    columns: dict[int, str] = {}
    for index, value in enumerate(header):
        if isinstance(value, str) and value.strip().casefold() in by_header:
            columns[index] = by_header[value.strip().casefold()]
    return columns


def _describe(problem: FieldProblem, sheet: SheetSpec) -> str:
    if not problem.column:
        return problem.message
    return f"{sheet.column(problem.column).header}: {problem.message}"


def _to_issues(
    problems: Sequence[FieldProblem],
    sheet: SheetSpec,
    columns: dict[int, str],
    row: int,
    severity: IssueSeverity,
) -> list[Issue]:
    index_by_key = {key: i for i, key in columns.items()}
    issues = []
    for p in problems:
        header = sheet.column(p.column).header if p.column else None
        letter = get_column_letter(index_by_key[p.column] + 1) if p.column in index_by_key else None
        issues.append(
            Issue(
                severity=severity,
                code=p.code,
                message=p.message,
                sheet=sheet.title,
                row=row,
                column=header,
                column_letter=letter,
            )
        )
    return issues


def parse_draft_safely(spec: QuestionTypeSpec, reader: RowReader) -> DraftBase | None:
    """Run a type's row parser; a model-level rule it didn't pre-check becomes a row problem."""
    try:
        return spec.parse_row(reader)
    except ValidationError as exc:
        for error in exc.errors():
            reader.problem("", IssueCode.INVALID_VALUE, str(error.get("msg", "invalid row")))
        return None
