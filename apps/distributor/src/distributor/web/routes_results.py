"""Results pages: exams with results, one exam's report (count check + marks), CSV, disputes."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.auth import SignedIn
from distributor.controllers.marks import MarksController
from distributor.web.deps import current_user, get_session
from distributor.web.templating import templates

router = APIRouter(prefix="/results", tags=["Results"])

ExamIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
StudentIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
DigestPath = Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")]


def _page(request: Request, name: str, signed_in: SignedIn, **context: object) -> Response:
    return templates.TemplateResponse(
        request, name, {"user": signed_in.user, "section": "results", **context}
    )


@router.get("")
async def results_list(
    request: Request,
    archived: bool = Query(False),
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    exams = await MarksController(session).exams(signed_in.user, archived=archived)
    return _page(
        request, "results.html", signed_in, exams=exams, archived=archived, now=datetime.now(UTC)
    )


@router.get("/{exam_id}")
async def exam_report(
    request: Request,
    exam_id: ExamIdPath,
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    report = await MarksController(session).report(exam_id, signed_in.user, datetime.now(UTC))
    return _page(request, "results_exam.html", signed_in, report=report)


@router.get("/{exam_id}/results.csv")
async def exam_csv(
    exam_id: ExamIdPath,
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    filename, data = await MarksController(session).csv_export(
        exam_id, signed_in.user, datetime.now(UTC)
    )
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{exam_id}/students/{student_id}")
async def student_review(
    request: Request,
    exam_id: ExamIdPath,
    student_id: StudentIdPath,
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    review = await MarksController(session).review(exam_id, student_id, signed_in.user)
    return _page(request, "results_student.html", signed_in, review=review)


@router.get("/{exam_id}/images/{digest}")
async def exam_image(
    exam_id: ExamIdPath,
    digest: DigestPath,
    signed_in: SignedIn = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    image = await MarksController(session).image(exam_id, digest, signed_in.user)
    return Response(
        image.data, media_type=image.media_type, headers={"Cache-Control": "private, max-age=3600"}
    )
