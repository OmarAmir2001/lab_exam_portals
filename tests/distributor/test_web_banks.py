import io
import re

import pytest
from distributor.models import tables as t
from exam_core.enums import QuestionType
from openpyxl import load_workbook
from sqlalchemy import func, select

from tests.distributor.helpers import add_doctor, sample_upload, signed_in
from tests.exam_core.test_images import image_bytes, make_zip

UPLOAD_ID = re.compile(r"/uploads/([0-9a-f-]{36})")


async def _upload(doctor, data: bytes, images: bytes | None = None, code: str = "CS101"):
    files = {"workbook": ("bank.xlsx", data, "application/octet-stream")}
    if images is not None:
        files["images"] = ("pics.zip", images, "application/zip")
    return await doctor.client.post(
        f"/subjects/{code}/uploads", data={"csrf_token": doctor.csrf}, files=files
    )


async def _current_count(db) -> int:
    async with db.sessionmaker() as session:
        return await session.scalar(select(func.count()).where(t.Question.is_current))


@pytest.fixture
async def doctor(db, settings):
    await add_doctor(db, settings, "dr.amal", "CS101")
    await add_doctor(db, settings, "dr.omar", "IS201")
    return await signed_in(db, settings, "dr.amal")


@pytest.mark.parametrize(
    "path",
    [
        "/subjects/IS201",
        "/subjects/IS201/template.xlsx?types=mcq",
        "/subjects/IS201/bank.xlsx",
        "/subjects/IS201/questions",
        "/subjects/IS201/recipes/new",
        f"/subjects/IS201/images/{'a' * 64}",
        "/subjects/NOPE",
    ],
)
async def test_other_doctors_subjects_are_not_found(doctor, path) -> None:
    assert (await doctor.client.get(path)).status_code == 404


async def test_template_download_has_only_chosen_types(doctor) -> None:
    response = await doctor.client.get("/subjects/CS101/template.xlsx?types=mcq&types=word_bank")
    assert response.status_code == 200
    assert "spreadsheetml" in response.headers["content-type"]
    sheets = load_workbook(io.BytesIO(response.content)).sheetnames
    assert sheets == [
        "Instructions",
        "MCQ",
        "Word bank",
        "_meta",
    ]
    mcq_rows = load_workbook(io.BytesIO(response.content))["MCQ"].iter_rows(
        min_row=2, values_only=True
    )
    assert len([r for r in mcq_rows if any(r)]) == 10  # filled with examples to overwrite
    assert (await doctor.client.get("/subjects/CS101/template.xlsx")).status_code == 400


async def test_upload_report_preview_and_approve(doctor, db) -> None:
    data = sample_upload()
    response = await _upload(doctor, data)
    assert response.status_code == 303
    report = await doctor.client.get(response.headers["location"])
    assert report.status_code == 200
    assert "Questions ready" in report.text and "Preview" in report.text
    home = await doctor.client.get("/subjects")  # the pending upload is the doctor's next step
    assert "Needs your attention" in home.text and "1 upload waiting for your review" in home.text
    subject = await doctor.client.get("/subjects/CS101")
    assert "Next step" in subject.text and "Review upload" in subject.text

    again = await _upload(doctor, data)  # the same file again: the same pending upload
    assert (
        UPLOAD_ID.search(again.headers["location"])[1]
        == UPLOAD_ID.search(response.headers["location"])[1]
    )

    upload_id = UPLOAD_ID.search(response.headers["location"])[1]
    approve = await doctor.client.post(
        f"/subjects/CS101/uploads/{upload_id}/approve", data={"csrf_token": doctor.csrf}
    )
    assert approve.status_code == 303
    assert await _current_count(db) == 24
    twice = await doctor.client.post(
        f"/subjects/CS101/uploads/{upload_id}/approve", data={"csrf_token": doctor.csrf}
    )
    assert twice.status_code == 400 and "already approved" in twice.text
    home = await doctor.client.get("/subjects/CS101")
    assert "Multiple choice" in home.text


async def test_editing_an_exported_bank_creates_versions_only_for_changes(doctor, db) -> None:
    first = await _upload(doctor, sample_upload())
    upload_id = UPLOAD_ID.search(first.headers["location"])[1]
    await doctor.client.post(
        f"/subjects/CS101/uploads/{upload_id}/approve", data={"csrf_token": doctor.csrf}
    )
    exported = await doctor.client.get("/subjects/CS101/bank.xlsx")
    wb = load_workbook(io.BytesIO(exported.content))
    ws = wb["True-False"]
    headers = [c.value for c in ws[1]]
    edited_id = ws.cell(row=2, column=1).value
    ws.cell(row=2, column=headers.index("Statement") + 1).value = "An edited statement."
    buffer = io.BytesIO()
    wb.save(buffer)

    second = await _upload(doctor, buffer.getvalue())
    second_id = UPLOAD_ID.search(second.headers["location"])[1]
    await doctor.client.post(
        f"/subjects/CS101/uploads/{second_id}/approve", data={"csrf_token": doctor.csrf}
    )
    async with db.sessionmaker() as session:
        versions = (
            await session.scalars(select(t.Question.version).where(t.Question.id == edited_id))
        ).all()
        current = await session.scalar(
            select(t.Question).where(t.Question.id == edited_id, t.Question.is_current)
        )
    assert sorted(versions) == [1, 2]
    assert current.public["text"] == "An edited statement."
    assert await _current_count(db) == 24  # nothing duplicated


async def test_unknown_ids_are_reported_not_imported(doctor) -> None:
    from tests.exam_core.test_spreadsheet import GOOD_TF, blank, fill  # template helpers

    data = fill(blank(), {QuestionType.TRUE_FALSE: [{**GOOD_TF, "id": "q-not-in-bank"}]})
    response = await _upload(doctor, _retarget(data, "CS101"))
    report = await doctor.client.get(response.headers["location"])
    assert "no question with this ID in this subject" in report.text


def _retarget(data: bytes, subject: str) -> bytes:
    wb = load_workbook(io.BytesIO(data))
    wb["_meta"]["B2"] = subject
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


async def test_question_text_is_escaped_in_preview(doctor) -> None:
    from tests.exam_core.test_spreadsheet import GOOD_MCQ, blank, fill

    evil = {**GOOD_MCQ, "question": '<script>alert("x")</script> what?', "option_a": "<b>3</b>"}
    data = _retarget(fill(blank(), {QuestionType.MCQ: [evil]}), "CS101")
    report = await doctor.client.get((await _upload(doctor, data)).headers["location"])
    assert "<script>alert" not in report.text and "&lt;script&gt;" in report.text
    assert "<b>3</b>" not in report.text


async def test_upload_limits_and_types(doctor, settings) -> None:
    wrong = await doctor.client.post(
        "/subjects/CS101/uploads",
        data={"csrf_token": doctor.csrf},
        files={"workbook": ("bank.csv", b"a,b", "text/csv")},
    )
    assert wrong.status_code == 400
    big = await _upload(doctor, b"x" * (settings.IMPORT_XLSX_MAX_BYTES + 1))
    assert big.status_code == 413
    no_csrf = await doctor.client.post(
        "/subjects/CS101/uploads", files={"workbook": ("b.xlsx", b"x", "application/octet-stream")}
    )
    assert no_csrf.status_code == 403


async def test_images_upload_and_serve_only_to_the_owner(doctor, db, settings) -> None:
    from tests.exam_core.test_spreadsheet import GOOD_MCQ, blank, fill

    data = _retarget(
        fill(blank(), {QuestionType.MCQ: [{**GOOD_MCQ, "image": "tree.png"}]}), "CS101"
    )
    response = await _upload(doctor, data, make_zip({"tree.png": image_bytes("PNG")}))
    report = await doctor.client.get(response.headers["location"])
    src = re.search(r'src="(/subjects/CS101/images/[0-9a-f]{64})"', report.text)[1]
    image = await doctor.client.get(src)
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"

    other = await signed_in(db, settings, "dr.omar")
    assert (await other.client.get(src.replace("CS101", "IS201"))).status_code == 404
