"""Question banks: templates, uploads (report + preview), approval into versioned questions."""

import asyncio
import hashlib
import itertools
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from exam_core.enums import IssueCode, IssueSeverity, QuestionType
from exam_core.questions import REGISTRY, AuthoredQuestion, PublicQuestion, materialize
from exam_core.questions.base import DraftBase
from exam_core.questions.registry import AnswerKey
from exam_core.report import Issue
from exam_core.spreadsheet.parser import parse_question_file
from exam_core.spreadsheet.template import build_template
from pydantic import TypeAdapter
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import AuditAction, UploadStatus
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, ImageRepo, QuestionRepo, UploadRepo, end_read
from distributor.settings import Settings
from distributor.signals import Signal, SignalError

PUBLIC_ADAPTER: TypeAdapter[Any] = TypeAdapter(PublicQuestion)
KEY_ADAPTER: TypeAdapter[Any] = TypeAdapter(AnswerKey)
QUESTION_ID_PREFIX = "q"


def new_question_id() -> str:
    return f"{QUESTION_ID_PREFIX}{secrets.token_hex(8)}"


def draft_from_json(data: dict[str, Any]) -> DraftBase:
    return REGISTRY[QuestionType(data["type"])].draft_model.model_validate(data)


def content_hash(draft: DraftBase, image_sha256: str | None) -> str:
    body = draft.model_dump_json(exclude={"id", "image_name"})
    return hashlib.sha256(f"{body}|{image_sha256 or ''}".encode()).hexdigest()


def public_question(row: t.Question) -> Any:
    return PUBLIC_ADAPTER.validate_python(row.public)


@dataclass(frozen=True)
class UploadFiles:
    filename: str
    xlsx: bytes
    images_zip: bytes | None


@dataclass(frozen=True)
class PreviewItem:
    sheet: str
    row: int
    question: Any  # a PublicQuestion, shown exactly as students would get it
    edits_id: str | None
    key_summary: str  # shown to the doctor only, never to students


OPTION_LETTERS = "ABCDEF"


def key_summary(authored: AuthoredQuestion) -> str:
    """The correct answer in words, for the doctor's review of their own upload."""
    question, key = authored.question, authored.key
    if question.type is QuestionType.MCQ:
        letters = [
            OPTION_LETTERS[i]
            for i, o in enumerate(question.options)
            if o.id in key.correct_option_ids
        ]
        return "Correct: " + ", ".join(letters)
    if question.type is QuestionType.TRUE_FALSE:
        return "Correct: " + ("True" if key.correct else "False")
    words = {w.id: w.text for w in question.bank}
    return "  ·  ".join(f"[{n}] {words[w]}" for n, w in sorted(key.blanks.items()))


@dataclass(frozen=True)
class ApprovalSummary:
    created: int
    new_versions: int
    unchanged: int


class BankController:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    # ---- templates -----------------------------------------------------------------------

    async def template(self, subject: t.Subject, types: Sequence[QuestionType]) -> bytes:
        if not types:
            raise SignalError(Signal.NO_TYPES_CHOSEN)
        return await asyncio.to_thread(build_template, subject.code, list(types), subject.chapters)

    async def export(self, subject: t.Subject) -> bytes:
        """The current bank as a filled template, so edits update the same questions."""
        rows = await QuestionRepo(self.session).current_bank(subject.id)
        await end_read(self.session)
        existing = [
            (
                AuthoredQuestion(
                    question=PUBLIC_ADAPTER.validate_python(r.public),
                    key=KEY_ADAPTER.validate_python(r.key),
                ),
                r.image_name,
            )
            for r in rows
        ]
        types = sorted({QuestionType(r.type) for r in rows}) or list(QuestionType)
        return await asyncio.to_thread(
            build_template, subject.code, types, subject.chapters, existing
        )

    # ---- uploads -------------------------------------------------------------------------

    async def create_upload(self, subject: t.Subject, user: t.User, files: UploadFiles) -> t.Upload:
        """Parse, report and stage an upload. Re-sending the same files returns the pending one."""
        digest = hashlib.sha256()
        digest.update(files.xlsx)
        digest.update(b"\x00")
        digest.update(files.images_zip or b"")
        upload_hash = digest.hexdigest()

        existing = await UploadRepo(self.session).pending_with_hash(subject.id, upload_hash)
        await end_read(self.session)
        if existing is not None:
            return existing

        result = await asyncio.to_thread(
            parse_question_file,
            files.xlsx,
            subject=subject.code,
            chapters=subject.chapters,
            limits=self.settings.import_limits,
            images_zip=files.images_zip,
        )
        try:
            async with self.session.begin():
                questions = QuestionRepo(self.session)
                edited_ids = [r.draft.id for r in result.accepted if r.draft.id]
                known = await questions.current_for_ids(subject.id, edited_ids)
                issues = list(result.issues)
                drafts = []
                for row in result.accepted:
                    if row.draft.id is not None and row.draft.id not in known:
                        issues.append(
                            Issue(
                                severity=IssueSeverity.ERROR,
                                code=IssueCode.BAD_REFERENCE,
                                sheet=row.sheet,
                                row=row.row,
                                column="ID",
                                message="no question with this ID in this subject; clear the ID "
                                "to add it as a new question",
                            )
                        )
                        continue
                    drafts.append(
                        {
                            "sheet": row.sheet,
                            "row": row.row,
                            "draft": row.draft.model_dump(mode="json"),
                        }
                    )
                images = ImageRepo(self.session)
                for image in result.images.images.values():
                    await images.store(
                        image.sha256, image.media_type.value, image.width, image.height, image.data
                    )
                upload = await UploadRepo(self.session).create(
                    subject_id=subject.id,
                    uploaded_by=user.id,
                    filename=files.filename[:255],
                    content_hash=upload_hash,
                    issues=[i.model_dump(mode="json") for i in issues],
                    drafts=drafts,
                    image_names={k: v.sha256 for k, v in result.images.images.items()},
                    rejected_file=result.rejected_file,
                )
                await AuditRepo(self.session).record(
                    user.username,
                    AuditAction.UPLOAD,
                    subject=subject.code,
                    upload_id=str(upload.id),
                    accepted=len(drafts),
                    errors=sum(1 for i in issues if i.severity is IssueSeverity.ERROR),
                )
        except IntegrityError:  # the same files raced in from a double submit
            same = await UploadRepo(self.session).pending_with_hash(subject.id, upload_hash)
            await end_read(self.session)
            if same is None:
                raise
            return same
        return upload

    async def get_upload(self, subject: t.Subject, upload_id: uuid.UUID) -> t.Upload:
        upload = await UploadRepo(self.session).get_for_subject(upload_id, subject.id)
        await end_read(self.session)
        if upload is None:
            raise SignalError(Signal.NOT_FOUND)
        return upload

    @staticmethod
    def preview(subject: t.Subject, upload: t.Upload) -> list[PreviewItem]:
        """Materialize the drafts with throwaway IDs so they render as a student would see them."""
        counter = itertools.count(1)
        items = []
        for entry in upload.drafts:
            draft = draft_from_json(entry["draft"])
            image = (
                upload.image_names.get(draft.image_name.casefold()) if draft.image_name else None
            )
            authored = materialize(
                draft,
                question_id=draft.id
                or f"preview-{entry['sheet'][:8]}-{entry['row']}".replace(" ", ""),
                version=1,
                subject=subject.code,
                image=image,
                new_id=lambda: f"p{next(counter):05d}",
            )
            items.append(
                PreviewItem(
                    entry["sheet"], entry["row"], authored.question, draft.id, key_summary(authored)
                )
            )
        return items

    async def recent_uploads(self, subject: t.Subject) -> list[t.Upload]:
        uploads = await UploadRepo(self.session).list_for_subject(subject.id)
        await end_read(self.session)
        return uploads

    async def approve(
        self, subject: t.Subject, upload_id: uuid.UUID, user: t.User
    ) -> ApprovalSummary:
        """Turn a pending upload's valid rows into bank questions, in one transaction.

        New rows get a new permanent ID. A row carrying an existing ID becomes a new version
        of that question only if its content changed; nothing sent out changes silently.
        """
        created = new_versions = unchanged = 0
        async with self.session.begin():
            upload = await UploadRepo(self.session).get_for_subject(
                upload_id, subject.id, lock=True
            )
            if upload is None:
                raise SignalError(Signal.NOT_FOUND)
            if upload.status is not UploadStatus.PENDING:
                raise SignalError(Signal.UPLOAD_NOT_PENDING)
            if not upload.drafts:
                raise SignalError(Signal.UPLOAD_HAS_NO_QUESTIONS)

            questions = QuestionRepo(self.session)
            drafts = [draft_from_json(e["draft"]) for e in upload.drafts]
            current = await questions.current_for_ids(
                subject.id, [d.id for d in drafts if d.id], lock=True
            )
            for draft in drafts:
                image = (
                    upload.image_names.get(draft.image_name.casefold())
                    if draft.image_name
                    else None
                )
                digest = content_hash(draft, image)
                if draft.id is not None:
                    previous = current.get(draft.id)
                    if previous is None:
                        raise SignalError(Signal.UPLOAD_NOT_PENDING, "a question changed meanwhile")
                    if previous.content_hash == digest:
                        unchanged += 1
                        continue
                    question_id, version = draft.id, previous.version + 1
                    await questions.retire_current(question_id)
                    new_versions += 1
                else:
                    question_id, version = new_question_id(), 1
                    created += 1
                authored = materialize(
                    draft,
                    question_id=question_id,
                    version=version,
                    subject=subject.code,
                    image=image,
                )
                await questions.add(
                    id=question_id,
                    version=version,
                    subject_id=subject.id,
                    type=draft.type.value,
                    chapter=draft.chapter,
                    difficulty=draft.difficulty.value,
                    public=authored.question.model_dump(mode="json"),
                    key=authored.key.model_dump(mode="json"),
                    image_sha256=image,
                    image_name=draft.image_name,
                    content_hash=digest,
                    upload_id=upload.id,
                    created_by=user.id,
                )
            upload.status = UploadStatus.APPROVED
            upload.decided_at = datetime.now(UTC)
            upload.decided_by = user.id
            await AuditRepo(self.session).record(
                user.username,
                AuditAction.UPLOAD_APPROVED,
                subject=subject.code,
                upload_id=str(upload.id),
                created=created,
                new_versions=new_versions,
                unchanged=unchanged,
            )
        return ApprovalSummary(created, new_versions, unchanged)

    async def discard(self, subject: t.Subject, upload_id: uuid.UUID, user: t.User) -> None:
        async with self.session.begin():
            upload = await UploadRepo(self.session).get_for_subject(
                upload_id, subject.id, lock=True
            )
            if upload is None:
                raise SignalError(Signal.NOT_FOUND)
            if upload.status is UploadStatus.DISCARDED:
                return
            if upload.status is not UploadStatus.PENDING:
                raise SignalError(Signal.UPLOAD_NOT_PENDING)
            upload.status = UploadStatus.DISCARDED
            upload.decided_at = datetime.now(UTC)
            upload.decided_by = user.id
            await AuditRepo(self.session).record(
                user.username, AuditAction.UPLOAD_DISCARDED, upload_id=str(upload.id)
            )

    # ---- the bank ------------------------------------------------------------------------

    async def bank_page(
        self, subject: t.Subject, after_id: str = "", limit: int = 50
    ) -> list[t.Question]:
        rows = await QuestionRepo(self.session).page(subject.id, after_id, limit)
        await end_read(self.session)
        return rows

    async def bank_stats(self, subject: t.Subject) -> list[tuple[str, int, str, int]]:
        stats = await QuestionRepo(self.session).stats(subject.id)
        await end_read(self.session)
        return stats

    async def image_for_subject(self, subject: t.Subject, sha256: str) -> t.Image:
        images = ImageRepo(self.session)
        allowed = await images.used_by_subject(sha256, subject.id)
        image = await images.get(sha256) if allowed else None
        await end_read(self.session)
        if image is None:
            raise SignalError(Signal.NOT_FOUND)
        return image
