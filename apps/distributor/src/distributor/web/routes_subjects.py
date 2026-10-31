"""Subjects: bank overview, template download, upload -> report + preview -> approve; retiring
and deleting questions."""

import uuid
from typing import Annotated

from exam_core.enums import Difficulty, IssueSeverity, QuestionType
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi import Path as PathParam
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.auth import SignedIn
from distributor.controllers.banks import BankController, UploadFiles, public_question
from distributor.controllers.lifecycle import LifecycleError, QuestionLifecycle
from distributor.controllers.recipes import RecipeController
from distributor.models import tables as t
from distributor.models.repositories import SubjectRepo, end_read
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web.deps import (
    current_user,
    get_session,
    get_settings,
    owned_subject,
    owned_subject_confirmed,
    require_csrf,
)
from distributor.web.templating import templates

router = APIRouter(tags=["Subjects"])

XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
READ_CHUNK = 1024 * 1024
BANK_PAGE_SIZE = 50


async def read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload, enforcing the limit on bytes actually received (not the claimed size)."""
    if file.size is not None and file.size > max_bytes:
        raise SignalError(Signal.UPLOAD_TOO_LARGE)
    chunks, total = [], 0
    while chunk := await file.read(READ_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise SignalError(Signal.UPLOAD_TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


def bank_matrix(
    stats: list[tuple[str, int, str, int]], chapters: list[int]
) -> list[dict[str, object]]:
    """Pivot (type, chapter, difficulty, count) rows into one row per type for the bank table."""
    rows: dict[str, dict[str, object]] = {}
    for qtype, chapter, difficulty, count in stats:
        row = rows.setdefault(
            qtype,
            {
                "type": qtype,
                "chapters": dict.fromkeys(chapters, 0),
                "total": 0,
                "difficulty": {d.value: 0 for d in Difficulty},
            },
        )
        row["chapters"][chapter] = row["chapters"].get(chapter, 0) + count  # type: ignore[index]
        row["difficulty"][difficulty] += count  # type: ignore[index]
        row["total"] += count  # type: ignore[operator]
    return [rows[t.value] for t in QuestionType if t.value in rows]


def _xlsx(data: bytes, filename: str) -> Response:
    return Response(
        data,
        media_type=XLSX_MEDIA,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/subjects")
async def subjects(
    request: Request,
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    rows = await SubjectRepo(session).summaries(signed_in.user.id)
    await end_read(session)
    return templates.TemplateResponse(
        request,
        "subjects.html",
        {"user": signed_in.user, "subjects": rows, "todo": _attention(rows), "section": "subjects"},
    )


def _attention(rows: list) -> list[tuple[t.Subject, str, int]]:
    """What the doctor should do next, most urgent first: uploads to review, draft recipes,
    empty banks."""
    todo: list[tuple[t.Subject, str, int]] = []
    for kind in ("upload", "recipe", "empty"):
        for subject, questions, pending, _recipes, drafts in rows:
            if kind == "upload" and pending:
                todo.append((subject, kind, pending))
            elif kind == "recipe" and drafts:
                todo.append((subject, kind, drafts))
            elif kind == "empty" and not questions and not pending:
                todo.append((subject, kind, 0))
    return todo


@router.get("/subjects/{code}")
async def subject_home(
    request: Request,
    done: Signal | None = None,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    banks = BankController(session, settings)
    return templates.TemplateResponse(
        request,
        "subject.html",
        {
            "user": signed_in.user,
            "subject": subject,
            "matrix": bank_matrix(await banks.bank_stats(subject), subject.chapters),
            "uploads": await banks.recent_uploads(subject),
            "recipes": await RecipeController(session, settings).list(subject),
            "types": list(QuestionType),
            "done": done,
        },
    )


@router.get("/subjects/{code}/template.xlsx")
async def download_template(
    types: Annotated[list[QuestionType], Query()] = [],  # noqa: B006 - FastAPI query list
    subject: t.Subject = Depends(owned_subject),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    data = await BankController(session, settings).template(subject, types)
    return _xlsx(data, f"{subject.code}_template.xlsx")


@router.get("/subjects/{code}/bank.xlsx")
async def export_bank(
    subject: t.Subject = Depends(owned_subject),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    data = await BankController(session, settings).export(subject)
    return _xlsx(data, f"{subject.code}_bank.xlsx")


@router.post("/subjects/{code}/uploads")
async def upload(
    workbook: UploadFile = File(...),
    images: UploadFile | None = File(None),
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    if not (workbook.filename or "").lower().endswith(".xlsx"):
        raise SignalError(Signal.UPLOAD_WRONG_TYPE)
    xlsx = await read_limited(workbook, settings.IMPORT_XLSX_MAX_BYTES)
    zip_bytes = None
    if images is not None and images.filename:
        if not images.filename.lower().endswith(".zip"):
            raise SignalError(Signal.UPLOAD_WRONG_TYPE)
        zip_bytes = await read_limited(images, settings.IMPORT_ZIP_MAX_BYTES)
    record = await BankController(session, settings).create_upload(
        subject, signed_in.user, UploadFiles(workbook.filename or "upload.xlsx", xlsx, zip_bytes)
    )
    return RedirectResponse(
        f"/subjects/{subject.code}/uploads/{record.id}", status.HTTP_303_SEE_OTHER
    )


@router.get("/subjects/{code}/uploads/{upload_id}")
async def upload_report(
    request: Request,
    upload_id: uuid.UUID,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    banks = BankController(session, settings)
    record = await banks.get_upload(subject, upload_id)
    issues = record.issues
    return templates.TemplateResponse(
        request,
        "upload.html",
        {
            "user": signed_in.user,
            "subject": subject,
            "upload": record,
            "errors": [i for i in issues if i["severity"] == IssueSeverity.ERROR.value],
            "warnings": [i for i in issues if i["severity"] == IssueSeverity.WARNING.value],
            "preview": banks.preview(subject, record),
        },
    )


@router.get("/subjects/{code}/uploads/{upload_id}/rejected.xlsx")
async def rejected_rows(
    upload_id: uuid.UUID,
    subject: t.Subject = Depends(owned_subject),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    record = await BankController(session, settings).get_upload(subject, upload_id)
    if record.rejected_file is None:
        raise SignalError(Signal.NOT_FOUND)
    return _xlsx(record.rejected_file, f"{subject.code}_rows_to_fix.xlsx")


@router.post("/subjects/{code}/uploads/{upload_id}/approve")
async def approve_upload(
    upload_id: uuid.UUID,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    await BankController(session, settings).approve(subject, upload_id, signed_in.user)
    return RedirectResponse(
        f"/subjects/{subject.code}?done={Signal.UPLOAD_APPROVED.value}", status.HTTP_303_SEE_OTHER
    )


@router.post("/subjects/{code}/uploads/{upload_id}/discard")
async def discard_upload(
    upload_id: uuid.UUID,
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    await BankController(session, settings).discard(subject, upload_id, signed_in.user)
    return RedirectResponse(
        f"/subjects/{subject.code}?done={Signal.UPLOAD_DISCARDED.value}", status.HTTP_303_SEE_OTHER
    )


QUESTION_DONE = {
    "password_confirmed": "Password confirmed. Press the button again to continue.",
    "retired": "Question retired: it left the bank and new exams. Exams that used it still mark.",
    "restored": "Question restored to the bank.",
    "deleted": "Question deleted.",
}
QuestionIdPath = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


async def _bank_page(
    request: Request,
    subject: t.Subject,
    user: t.User,
    session: AsyncSession,
    settings: Settings,
    *,
    retired: bool = False,
    after: str = "",
    offset: int = 0,
    done: str = "",
    error: str | None = None,
) -> Response:
    """The bank (current questions, paged) or the retired list, with usage per question."""
    lifecycle = QuestionLifecycle(session)
    more = False
    if retired:
        page = await lifecycle.retired(subject.id)
    else:
        rows = await BankController(session, settings).bank_page(subject, after, BANK_PAGE_SIZE + 1)
        page, more = rows[:BANK_PAGE_SIZE], len(rows) > BANK_PAGE_SIZE
    usage = await lifecycle.usage_report(subject.id, [r.id for r in page])
    return templates.TemplateResponse(
        request,
        "bank_retired.html" if retired else "bank.html",
        {
            "user": user,
            "subject": subject,
            "questions": [(r, public_question(r)) for r in page],
            "usage": usage,
            "next_after": page[-1].id if more and page else None,
            "offset": offset,
            "done": QUESTION_DONE.get(done),
            "error": error,
        },
        status_code=status.HTTP_400_BAD_REQUEST if error else status.HTTP_200_OK,
    )


@router.get("/subjects/{code}/questions")
async def bank(
    request: Request,
    after: str = Query("", max_length=64),
    offset: int = Query(0, ge=0, le=100_000),
    done: str = Query("", max_length=32),
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return await _bank_page(
        request, subject, signed_in.user, session, settings, after=after, offset=offset, done=done
    )


@router.get("/subjects/{code}/questions/retired")
async def retired_questions(
    request: Request,
    done: str = Query("", max_length=32),
    subject: t.Subject = Depends(owned_subject),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return await _bank_page(
        request, subject, signed_in.user, session, settings, retired=True, done=done
    )


async def _question_action(
    request: Request,
    action: str,
    subject: t.Subject,
    question_id: str,
    user: t.User,
    session: AsyncSession,
    settings: Settings,
    *,
    retired_page: bool,
) -> Response:
    lifecycle = QuestionLifecycle(session)
    try:
        if action == "retire":
            await lifecycle.retire(subject, question_id, user.username)
        elif action == "restore":
            await lifecycle.restore(subject, question_id, user.username)
        else:
            await lifecycle.delete(subject, question_id, user.username)
    except LifecycleError as exc:
        return await _bank_page(
            request, subject, user, session, settings, retired=retired_page, error=str(exc)
        )
    done = {"retire": "retired", "restore": "restored", "delete": "deleted"}[action]
    back = f"/subjects/{subject.code}/questions" + ("/retired" if retired_page else "")
    return RedirectResponse(f"{back}?done={done}", status.HTTP_303_SEE_OTHER)


@router.post("/subjects/{code}/questions/{question_id}/retire")
async def retire_question(
    request: Request,
    question_id: QuestionIdPath,
    subject: t.Subject = Depends(owned_subject_confirmed),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return await _question_action(
        request,
        "retire",
        subject,
        question_id,
        signed_in.user,
        session,
        settings,
        retired_page=False,
    )


@router.post("/subjects/{code}/questions/{question_id}/restore")
async def restore_question(
    request: Request,
    question_id: QuestionIdPath,
    subject: t.Subject = Depends(owned_subject_confirmed),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return await _question_action(
        request,
        "restore",
        subject,
        question_id,
        signed_in.user,
        session,
        settings,
        retired_page=True,
    )


@router.post("/subjects/{code}/questions/{question_id}/delete")
async def delete_question(
    request: Request,
    question_id: QuestionIdPath,
    confirm: str = Form(""),
    back_to: str = Form("bank"),
    subject: t.Subject = Depends(owned_subject_confirmed),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    retired_page = back_to == "retired"
    if confirm != "yes":
        return await _bank_page(
            request,
            subject,
            signed_in.user,
            session,
            settings,
            retired=retired_page,
            error="Tick the box to confirm the question is deleted for good.",
        )
    return await _question_action(
        request,
        "delete",
        subject,
        question_id,
        signed_in.user,
        session,
        settings,
        retired_page=retired_page,
    )


@router.get("/subjects/{code}/images/{sha256}")
async def image(
    sha256: str,
    subject: t.Subject = Depends(owned_subject),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
        raise SignalError(Signal.NOT_FOUND)
    found = await BankController(session, settings).image_for_subject(subject, sha256)
    return Response(
        found.data, media_type=found.media_type, headers={"Cache-Control": "private, max-age=3600"}
    )
