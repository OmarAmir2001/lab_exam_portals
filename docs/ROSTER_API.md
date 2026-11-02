# Roster API: what Momtahan needs from the student information system

Momtahan's exam engine creates exams from a plan and fetches each course's students from the
institute's roster API. This page is the request to the team that provides that API: what we
call, what we expect back, and how we connect. Until the API exists, Momtahan runs with a
simulated source (synthetic students) so everything else can be tested.

If your API already exists in a different shape, send us its documentation: we adapt our client
(`apps/distributor/src/distributor/controllers/roster_source.py`) rather than ask you to change.
The essentials are the **fields** and the **guarantees** below.

## Summary of what we need

| # | Need | Details |
|---|---|---|
| 1 | One endpoint: the students of a course | `GET {base}/courses/{course_code}/students` |
| 2 | Per student: ID and name | `student_id` (as printed on the student's card), `name` (as it should appear on exam screens and results) |
| 3 | Optional: an exam password per student | Only if the institute wants students to use a password it already gives them. Otherwise we generate one per exam. |
| 4 | Read-only access with a token | A bearer token for one service account, read-only, scoped to course rosters |
| 5 | HTTPS reachable from the distributor server | The distributor is on the institute network; lab PCs never call the API |
| 6 | Term selection | Optional `term` parameter; without it, the current term |
| 7 | A test environment | A test base URL with fake students, so we can try it before using real data |

## The request

```
GET {base}/courses/{course_code}/students?page=1&term=2026-fall
Authorization: Bearer <token>
Accept: application/json
```

- `course_code`: the course as the institute codes it (letters, digits, `-`, `_`, up to 20
  characters), e.g. `CS101` or `CS101-A`. Our coordinator writes it in the plan; by default it is
  the subject code.
- `term` (optional): e.g. `2026-fall`. Tell us your term format. Without it: the current term.
- `page`: starting at 1. Return up to 500 students per page.

## The response (200)

```json
{
  "format_version": 1,
  "course_code": "CS101",
  "students": [
    {"student_id": "2026001", "name": "سارة أحمد"},
    {"student_id": "2026002", "name": "Omar Hassan", "password": "an-existing-password"}
  ],
  "next_page": 2
}
```

| Field | Required | Rules |
|---|---|---|
| `format_version` | yes | `1`. If the format ever changes, increase it so we never misread data. |
| `course_code` | yes | The course asked for (we check it). |
| `students` | yes | A list (may be empty on the last page). |
| `students[].student_id` | yes | Letters, digits, `-`, `_`; up to 32 characters; unique within the course. Leading zeros are kept (send it as a string). |
| `students[].name` | yes | UTF-8, up to 200 characters; Arabic and English are both fine. |
| `students[].password` | no | 1–128 characters, only if the institute wants students to use it for the exam (see below). |
| `next_page` | yes | The next page number, or `null` on the last page. |

Only **enrolled students who should sit the exam** belong in the list (not withdrawn ones).

## Errors

| Status | Meaning for us |
|---|---|
| 401 / 403 | The token is wrong or lacks access. We show "the roster API refused our token". |
| 404 | No such course (or term). We show "the roster API has no course X". |
| 429 / 5xx | Temporary. The coordinator checks the plan again later. |

Any JSON error body is fine; we don't parse it. Please don't redirect to a login page.

## Guarantees we rely on

- **Read-only.** We never write to your system.
- **Stable IDs.** A student's `student_id` doesn't change during a term (results are filed by it).
- **Complete pages.** Paging over the same course and term gives each student exactly once.
- **Reasonable size.** Up to 5,000 students per course, up to 100 pages, each page under 5 MB.
- **Answer within 20 seconds** per page (configurable on our side).

## About passwords (optional)

Students sign in to the exam PCs with their student ID and an exam password. If the API sends a
`password`, the student uses that one; it is checked exactly as given, and we store only a salted
Argon2id hash (never the password itself). If it doesn't, Momtahan generates a password per
student per exam, and the coordinator hands them out. **If you don't want to send passwords,
leave the field out**: the generated ones work everywhere.

## What we do with the data

- Names and IDs go into the exam's roster on the distributor, and into the sealed (encrypted,
  signed) package for each lab master. Lab PCs see only the signed-in student's own name.
- Rosters and results are kept for the retention period the coordinator sets, then removed.
- Our audit log records who ran each plan and which exams it created; students' data is never
  written to logs.

## Connecting (our side)

On the distributor server (`apps/distributor/.env`):

```
DISTRIBUTOR_ROSTER_SOURCE=http
DISTRIBUTOR_ROSTER_API_URL=https://sis.example.edu/api/roster/v1
DISTRIBUTOR_ROSTER_API_TOKEN=<the token you give us>
DISTRIBUTOR_ROSTER_API_TIMEOUT_SECONDS=20
```

HTTPS is required (only `localhost` may use plain HTTP, for testing). If your certificate comes
from an internal CA, give us the CA certificate to trust on the server.

## Please send us

1. The test and production base URLs.
2. A read-only token for each (through a secure channel, not email).
3. Your course code and term formats, with one example of each.
4. Whether the API will send exam passwords (yes / no).
5. Who to contact when it is down.
