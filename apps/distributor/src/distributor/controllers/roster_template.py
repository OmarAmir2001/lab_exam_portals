"""The roster template a coordinator fills for one lab of one exam: the Roster sheet (read by
`parse_roster`, which reads only the first sheet), bilingual instructions, and 10 explained
example rows on a grey sheet that is never read."""

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

ROSTER_TEMPLATE_FORMAT_VERSION = 1
ROSTER_SHEET = "Roster"
EXAMPLE_SHEET = "Example roster"
EXPLANATION_HEADER = "What this row shows"
TEMPLATE_ROWS = 2000

_COLUMNS: tuple[tuple[str, bool, str, int], ...] = (
    (
        "student_id",
        True,
        "Required. Letters, digits, - or _ (up to 32). Typed as text so "
        "leading zeros stay. Each student once per exam.",
        16,
    ),
    (
        "name",
        True,
        "Required. As it should appear on the exam PC, the proctor screen and the "
        "results. Arabic or English.",
        32,
    ),
    (
        "wave",
        False,
        "Optional. Whole number from 1. Give a wave to every student or to none; "
        "empty: the system fills waves by working PCs, in student ID order.",
        8,
    ),
    (
        "password",
        False,
        "Optional. The student's exam password if you already have one (used "
        "exactly as typed, never stored readable). Empty: Momtahan generates one.",
        24,
    ),
)
_REQUIRED_FILL = PatternFill("solid", fgColor="1E40AF")
_OPTIONAL_FILL = PatternFill("solid", fgColor="475569")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_WRAP = Alignment(wrap_text=True, vertical="top")

INSTRUCTIONS = (
    ("Student roster for one lab of one exam", "قائمة الطلاب لمعمل واحد في امتحان واحد"),
    ("", ""),
    (
        "Fill the first sheet (Roster). One student per row. Keep the header row as it is.",
        "املأ الورقة الأولى (Roster). طالب واحد في كل صف. لا تغيّر صف العناوين.",
    ),
    (
        "student_id (required): letters, digits, - or _ (up to 32). Each student once per exam.",
        "student_id (مطلوب): حروف أو أرقام أو - أو _ (حتى 32). كل طالب مرة واحدة في الامتحان.",
    ),
    (
        "name (required): as it should appear on the exam PC, the proctor screen and the results.",
        "name (مطلوب): كما يظهر على جهاز الامتحان وشاشة المراقب وفي النتائج.",
    ),
    (
        "wave (optional): 1, 2, 3 ... Each wave can't have more students than the lab's working "
        "PCs. Give a wave to every student or to none.",
        "wave (اختياري): 1، 2، 3 ... لا تزيد الدفعة عن عدد أجهزة المعمل العاملة. ضع دفعة لكل "
        "الطلاب أو لا تضع لأحد.",
    ),
    (
        "Leave the wave column empty to let the system fill the waves by working PCs, in student "
        "ID order.",
        "اترك عمود wave فارغًا ليوزّع النظام الطلاب على الدفعات حسب الأجهزة العاملة بترتيب الرقم.",
    ),
    (
        "password (optional): the student's exam password, if you have one. Used exactly as typed.",
        "password (اختياري): كلمة مرور الامتحان للطالب إن وُجدت. تُستخدم كما كُتبت تمامًا.",
    ),
    (
        "Leave it empty and Momtahan makes one per student (download them from the exam page). "
        "Students sign in with ID + password.",
        "اتركه فارغًا ليولّد النظام كلمة مرور لكل طالب (نزّلها من صفحة الامتحان). يسجّل الطالب "
        "دخوله بالرقم وكلمة المرور.",
    ),
    ("", ""),
    (
        "The grey sheet 'Example roster' shows 10 filled rows and what each one shows. It is never "
        "uploaded: fill the Roster sheet.",
        "الورقة الرمادية 'Example roster' فيها 10 صفوف مملوءة مع شرح كل صف. لا تُرفع أبدًا: "
        "املأ ورقة Roster.",
    ),
    (
        "Upload: Admin console > Exams > the exam > Roster, choose the lab, then the file.",
        "الرفع: لوحة الإدارة > الامتحانات > الامتحان > القائمة، اختر المعمل ثم الملف.",
    ),
    (
        "Uploading again replaces that lab's roster. Wave codes and passwords already given out "
        "stay the same.",
        "الرفع مرة أخرى يستبدل قائمة ذلك المعمل. رموز الدفعات وكلمات المرور التي سُلّمت لا تتغير.",
    ),
    (
        "A roster can't be changed after the exam is published (rebuild first) or once results "
        "arrive.",
        "لا يمكن تغيير القائمة بعد نشر الامتحان (أعد البناء أولًا) أو بعد وصول النتائج.",
    ),
    (
        "Every problem is reported at once (row and reason); nothing is imported until the file is "
        "clean.",
        "تُعرض كل المشكلات مرة واحدة (الصف والسبب)؛ ولا يُستورد شيء حتى يصبح الملف سليمًا.",
    ),
    (
        "Save as .xlsx (no macros). Up to 2000 students per file.",
        "احفظ بصيغة xlsx. (بدون ماكرو). حتى 2000 طالب في الملف.",
    ),
)

# Ten made-up students. All have a wave, because a roster gives waves to everyone or no one.
ROSTER_EXAMPLES: tuple[tuple[dict[str, Any], str], ...] = (
    (
        {"student_id": "2026001", "name": "سارة أحمد", "wave": 1},
        "An Arabic name. No password: Momtahan generates one for this exam.",
    ),
    ({"student_id": "2026002", "name": "Omar Hassan", "wave": 1}, "An English name, same wave."),
    (
        {"student_id": "0026003", "name": "مريم علي", "wave": 1},
        "An ID with leading zeros: the column is text, so the zeros stay.",
    ),
    (
        {"student_id": "2026004", "name": "Youssef Ibrahim", "wave": 1, "password": "Sun-Flower 7"},
        "A password you already have for this student: used exactly as typed (case, spaces).",
    ),
    (
        {"student_id": "CS-2026-005", "name": "Nour El-Din Mahmoud", "wave": 1},
        "IDs may contain letters, - and _.",
    ),
    (
        {"student_id": "2026006", "name": "ليلى حسن", "wave": 2},
        "Wave 2: these students start after wave 1 finishes.",
    ),
    (
        {"student_id": "2026007", "name": "Karim Adel", "wave": 2, "password": "k4rim-2026"},
        "Another provided password; others in the file can still be empty.",
    ),
    (
        {"student_id": "2026008", "name": "منى سعيد", "wave": 2},
        "Rows can be in any order; waves are what matters.",
    ),
    (
        {"student_id": "2026009", "name": "Hassan Farouk", "wave": 2},
        "Each wave at most the lab's working PCs (the upload says if a wave is too big).",
    ),
    (
        {"student_id": "2026010", "name": "Ahmed Mostafa", "wave": 3},
        "A last, smaller wave is fine.",
    ),
)


def _headers(ws: Any, explained: bool) -> None:
    for col, (name, required, help_text, width) in enumerate(_COLUMNS, start=1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.font = _HEADER_FONT
        cell.fill = _REQUIRED_FILL if required else _OPTIONAL_FILL
        if not explained:
            cell.comment = Comment(help_text, "Momtahan")
        ws.column_dimensions[cell.column_letter].width = width
    if explained:
        cell = ws.cell(row=1, column=len(_COLUMNS) + 1, value=EXPLANATION_HEADER)
        cell.font, cell.fill = _HEADER_FONT, _OPTIONAL_FILL
        ws.column_dimensions[cell.column_letter].width = 70
    ws.freeze_panes = "A2"


def build_roster_template() -> bytes:
    wb = Workbook()
    roster = wb.active
    roster.title = ROSTER_SHEET
    _headers(roster, explained=False)
    for row in range(2, TEMPLATE_ROWS + 2):
        roster.cell(row=row, column=1).number_format = "@"
        roster.cell(row=row, column=4).number_format = "@"
    wave = DataValidation(
        type="whole",
        operator="greaterThanOrEqual",
        formula1="1",
        allow_blank=True,
        showErrorMessage=True,
        errorTitle="Wave",
        error="A whole number from 1, or empty.",
    )
    wave.add(f"C2:C{TEMPLATE_ROWS + 1}")
    roster.add_data_validation(wave)

    help_ws = wb.create_sheet("Instructions")
    for en, ar in INSTRUCTIONS:
        help_ws.append([en, ar])
    help_ws.column_dimensions["A"].width = 90
    help_ws.column_dimensions["B"].width = 90
    for line in help_ws.iter_rows():
        for cell in line:
            cell.alignment = _WRAP
    help_ws["A1"].font = Font(bold=True)

    examples = wb.create_sheet(EXAMPLE_SHEET)
    examples.sheet_properties.tabColor = "94A3B8"
    _headers(examples, explained=True)
    for number, (row, explanation) in enumerate(ROSTER_EXAMPLES, start=2):
        for col, (name, *_rest) in enumerate(_COLUMNS, start=1):
            cell = examples.cell(row=number, column=col, value=row.get(name))
            if isinstance(cell.value, str):
                cell.data_type = "s"
                cell.number_format = "@"
        examples.cell(row=number, column=len(_COLUMNS) + 1, value=explanation).alignment = _WRAP

    meta = wb.create_sheet("_meta")
    meta.append(["format_version", ROSTER_TEMPLATE_FORMAT_VERSION])
    meta.append(["kind", "roster"])
    meta.sheet_state = "hidden"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
