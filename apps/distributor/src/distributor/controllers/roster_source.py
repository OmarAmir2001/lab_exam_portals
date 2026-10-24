"""Where the exam engine gets each course's students: the institute's roster API (the contract is
docs/ROSTER_API.md) or, until that exists, a simulated source of synthetic students.

Whatever the source says is checked like a roster file (IDs, names, duplicates, sizes) before
anything uses it. The source is chosen by settings (`DISTRIBUTOR_ROSTER_SOURCE`).
"""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from exam_core.student_auth import MAX_PASSWORD_CHARS
from exam_core.text import TextError, clean_text

from distributor.enums import RosterSourceKind
from distributor.settings import Settings

ROSTER_API_FORMAT_VERSION = 1
COURSE_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
NAME_MAX_CHARS = 200
MAX_STUDENTS = 5000
MAX_PAGES = 100
MAX_PAGE_BYTES = 5 * 1024 * 1024


class RosterSourceError(ValueError):
    """The source couldn't give a usable roster; the message says why, plainly."""


@dataclass(frozen=True)
class SourceStudent:
    student_id: str
    name: str
    password: str | None = None  # the student's exam password, if the source provides one


class RosterSource(Protocol):
    kind: RosterSourceKind

    async def students(self, course_code: str, term: str | None = None) -> list[SourceStudent]: ...


def check_course_code(course_code: str) -> str:
    if not COURSE_CODE_RE.fullmatch(course_code):
        raise RosterSourceError(f"course code {course_code!r}: letters, digits, - or _ (up to 20)")
    return course_code


def checked_students(raw: list[Any], *, where: str) -> list[SourceStudent]:
    """Validate students from a source, reporting the first few problems at once."""
    problems: list[str] = []
    out: list[SourceStudent] = []
    seen: set[str] = set()
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            problems.append(f"{where} student {i}: not an object")
            continue
        student_id = str(item.get("student_id") or "").strip()
        if not STUDENT_ID_RE.fullmatch(student_id):
            problems.append(f"{where} student {i}: student_id must be letters, digits, - or _")
            continue
        try:
            name = clean_text(str(item.get("name") or ""), NAME_MAX_CHARS)
        except TextError as exc:
            problems.append(f"{where} student {student_id}: name {exc}")
            continue
        if not name:
            problems.append(f"{where} student {student_id}: name is required")
            continue
        password = item.get("password")
        if password is not None and (
            not isinstance(password, str) or not 1 <= len(password) <= MAX_PASSWORD_CHARS
        ):
            problems.append(f"{where} student {student_id}: password must be 1 to 128 characters")
            continue
        if student_id in seen:
            problems.append(f"{where}: student {student_id} is listed twice")
            continue
        seen.add(student_id)
        out.append(SourceStudent(student_id, name, password))
    if problems:
        shown = problems[:5] + ([f"... and {len(problems) - 5} more"] if len(problems) > 5 else [])
        raise RosterSourceError("; ".join(shown))
    return out


# ---- simulated ---------------------------------------------------------------------------------

_FIRST = ("Ahmed", "Sara", "Omar", "Mariam", "Youssef", "Nour", "Karim", "Laila", "Hassan", "Mona")
_FIRST_AR = ("أحمد", "سارة", "عمر", "مريم", "يوسف", "نور", "كريم", "ليلى", "حسن", "منى")
_LAST = ("Hassan", "Ali", "Mahmoud", "Ibrahim", "Saeed", "Farouk", "Mostafa", "Adel")
_LAST_AR = ("حسن", "علي", "محمود", "إبراهيم", "سعيد", "فاروق", "مصطفى", "عادل")


class SimulatedRosterSource:
    """Synthetic students (IDs start with SIM) so the engine can run before the real API exists.
    The same course always gives the same students. Never use it for a real exam."""

    kind = RosterSourceKind.SIMULATED

    def __init__(self, students_per_course: int = 60) -> None:
        self.size = students_per_course

    def students_sync(self, course_code: str) -> list[SourceStudent]:
        check_course_code(course_code)
        seed = hashlib.sha256(course_code.encode()).digest()
        out = []
        for i in range(self.size):
            a, b = seed[i % 32], seed[(i * 7 + 3) % 32]
            if i % 3 == 0:  # about a third with Arabic names
                name = f"{_FIRST_AR[(a + i) % 10]} {_LAST_AR[(b + i) % 8]}"
            else:
                name = f"{_FIRST[(a + i) % 10]} {_LAST[(b + i) % 8]}"
            out.append(SourceStudent(f"SIM-{course_code}-{i + 1:03d}", name))
        return out

    async def students(self, course_code: str, term: str | None = None) -> list[SourceStudent]:
        return self.students_sync(course_code)


# ---- the institute's roster API ----------------------------------------------------------------


class HttpRosterSource:
    """GET {base}/courses/{course_code}/students?page=N[&term=T] with a bearer token, following
    `next_page`. The contract is in docs/ROSTER_API.md."""

    kind = RosterSourceKind.HTTP

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.transport = transport

    async def students(self, course_code: str, term: str | None = None) -> list[SourceStudent]:
        check_course_code(course_code)
        raw: list[Any] = []
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        async with httpx.AsyncClient(
            timeout=self.timeout, transport=self.transport, follow_redirects=False
        ) as client:
            page: int | None = 1
            pages = 0
            while page is not None:
                pages += 1
                if pages > MAX_PAGES:
                    raise RosterSourceError(f"the roster API sent more than {MAX_PAGES} pages")
                params: dict[str, Any] = {"page": page}
                if term:
                    params["term"] = term
                body = await self._get(client, course_code, params, headers)
                raw.extend(body["students"])
                if len(raw) > MAX_STUDENTS:
                    raise RosterSourceError(f"more than {MAX_STUDENTS} students in one course")
                page = body.get("next_page")
                if page is not None and (not isinstance(page, int) or page <= pages):
                    raise RosterSourceError("the roster API sent a bad next_page")
        students = checked_students(raw, where=f"roster API, course {course_code}:")
        if not students:
            raise RosterSourceError(f"the roster API has no students for course {course_code}")
        return students

    async def _get(
        self, client: httpx.AsyncClient, course: str, params: dict, headers: dict
    ) -> dict[str, Any]:
        url = f"{self.base_url}/courses/{course}/students"
        try:
            async with client.stream("GET", url, params=params, headers=headers) as response:
                status = response.status_code
                content = bytearray()
                if status == 200:
                    async for chunk in response.aiter_bytes():
                        content += chunk
                        if len(content) > MAX_PAGE_BYTES:
                            raise RosterSourceError("the roster API sent a page larger than 5 MB")
        except httpx.TimeoutException as exc:
            raise RosterSourceError("the roster API did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise RosterSourceError(f"cannot reach the roster API ({type(exc).__name__})") from exc
        if status in (401, 403):
            raise RosterSourceError("the roster API refused our token (check the token setting)")
        if status == 404:
            raise RosterSourceError(f"the roster API has no course {course}")
        if status != 200:
            raise RosterSourceError(f"the roster API answered HTTP {status}")
        try:
            body = json.loads(content)
        except ValueError as exc:
            raise RosterSourceError("the roster API's answer is not JSON") from exc
        if not isinstance(body, dict):
            raise RosterSourceError("the roster API's answer is not a JSON object")
        if body.get("format_version") != ROSTER_API_FORMAT_VERSION:
            raise RosterSourceError(
                f"the roster API sent format_version {body.get('format_version')!r}; "
                f"we read {ROSTER_API_FORMAT_VERSION}"
            )
        if body.get("course_code") != course:
            raise RosterSourceError(f"the roster API answered for another course than {course}")
        if not isinstance(body.get("students"), list):
            raise RosterSourceError("the roster API's answer has no students list")
        return body


async def fetch_all(
    source: RosterSource, course_codes: list[str], term: str | None
) -> dict[str, list[SourceStudent] | RosterSourceError]:
    """Each course's students (or the reason it failed), a few requests at a time."""
    limit = asyncio.Semaphore(4)

    async def one(code: str) -> list[SourceStudent] | RosterSourceError:
        async with limit:
            try:
                return await source.students(code, term)
            except RosterSourceError as exc:
                return exc

    codes = sorted(set(course_codes))
    results = await asyncio.gather(*(one(code) for code in codes))
    return dict(zip(codes, results, strict=True))


def roster_source(settings: Settings) -> RosterSource | None:
    """The configured source, or None when rosters are uploaded by hand."""
    match settings.ROSTER_SOURCE:
        case RosterSourceKind.SIMULATED:
            return SimulatedRosterSource(settings.ROSTER_SIMULATED_STUDENTS)
        case RosterSourceKind.HTTP:
            if not settings.ROSTER_API_URL or settings.ROSTER_API_TOKEN is None:
                raise RosterSourceError("the roster API is not configured")  # checked at startup
            return HttpRosterSource(
                settings.ROSTER_API_URL,
                settings.ROSTER_API_TOKEN.get_secret_value(),
                timeout=settings.ROSTER_API_TIMEOUT_SECONDS,
            )
    return None
