"""Builders for distributor tests: people, subjects, signed-in clients, sample files."""

import io
from dataclasses import dataclass

from distributor.controllers.auth import AuthController
from distributor.db import Database
from distributor.enums import UserRole
from distributor.models.repositories import SubjectRepo, UserRepo
from distributor.security import Passwords
from distributor.settings import Settings
from distributor.web.app import create_web_app
from exam_core.enums import QuestionType
from exam_core.spreadsheet.template import build_template
from exam_tools.sample_bank import CHAPTERS, generate_sample_bank
from httpx import AsyncClient
from openpyxl import Workbook

from tests.distributor.conftest import csrf_from, make_client

PASSWORD = "correct horse battery"


async def add_doctor(db: Database, settings: Settings, username: str, *subjects: str) -> None:
    async with db.sessionmaker() as session:
        await AuthController(session, settings, Passwords(settings)).create_user(
            username, username.title(), PASSWORD, UserRole.DOCTOR
        )
    async with db.sessionmaker() as session, session.begin():
        user = await UserRepo(session).by_username(username)
        repo = SubjectRepo(session)
        for code in subjects:
            subject = await repo.by_code(code) or await repo.create(code, f"{code} title", CHAPTERS)
            await repo.add_owner(subject.id, user.id)


@dataclass
class Doctor:
    client: AsyncClient
    csrf: str


async def signed_in(db: Database, settings: Settings, username: str) -> Doctor:
    app = create_web_app(settings)
    app.state.db = db
    client = await make_client(app)
    response = await client.post("/login", data={"username": username, "password": PASSWORD})
    assert response.status_code == 303, response.text
    page = await client.get("/subjects")
    return Doctor(client, csrf_from(page.text))


def sample_upload(subject: str = "CS101", per_chapter: int = 6) -> bytes:
    """A filled template with new questions (no IDs), as a doctor would upload it."""
    bank = [
        q for q in generate_sample_bank(per_chapter=per_chapter) if q.question.subject == subject
    ]
    return build_template(
        subject, list(QuestionType), CHAPTERS, existing=[(q, None) for q in bank], include_ids=False
    )


def roster_xlsx(rows: list[tuple]) -> bytes:
    """Rows of (student_id, name, wave) or (student_id, name, wave, password)."""
    wb = Workbook()
    ws = wb.active
    ws.append(["student_id", "name", "wave", "password"][: max(3, *(len(r) for r in rows))])
    for row in rows:
        ws.append(list(row))
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
