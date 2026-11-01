"""Simulated students: many student PCs writing an exam against a lab master at once.

Each simulated student behaves like the kiosk: reads its status, presses Start, loads its paper,
saves answers with increasing sequence numbers, changes an answer, re-sends an old write (the
master must ignore it) and a duplicate of the last one (safe to retry), then submits (twice:
submitting is idempotent) or walks away so the master locks it at the deadline.

Used two ways: `exam-tools simulate-students` against a real master over the lab network (each
PC from its own address), and the Phase 6 acceptance test in-process (same student code, an
ASGI transport per seat). The master knows a PC only by its source address.
"""

import asyncio
import random
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx

PORTAL = "/api/portal"
RETRYABLE_STATUSES = {502, 503, 504}

# question (as the portal sends it) -> answer (as the portal accepts it)
AnswerChooser = Callable[[dict[str, Any]], dict[str, Any]]


class Behaviour(StrEnum):
    SUBMIT = "submit"  # answers everything, then submits
    ABANDON = "abandon"  # answers about half, never submits: the master locks it at the deadline


@dataclass
class StudentRun:
    seat: int
    behaviour: Behaviour
    student_id: str = ""
    final_state: str = ""
    questions: int = 0
    saved: dict[str, dict[str, Any]] = field(default_factory=dict)  # what the master holds
    stale_ignored: int = 0
    requests: int = 0
    slowest_ms: float = 0.0
    errors: list[str] = field(default_factory=list)
    # request kind ("PUT /answers/{id}") -> each answer time in ms, for percentiles
    latencies: dict[str, list[float]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def random_answer(question: Mapping[str, Any], rng: random.Random) -> dict[str, Any]:
    """Any valid answer for a question (no answer keys needed)."""
    kind = question["type"]
    if kind == "mcq":
        ids = [o["id"] for o in question["options"]]
        count = 1 if question.get("selection", "single") == "single" else rng.randint(1, len(ids))
        return {"type": "mcq", "selected_option_ids": rng.sample(ids, count)}
    if kind == "true_false":
        return {"type": "true_false", "value": rng.random() < 0.5}
    if kind == "word_bank":
        import re

        blanks = sorted({int(n) for n in re.findall(r"\[(\d{1,2})\]", question["text"])})
        words = [w["id"] for w in question["bank"]]
        if question.get("allow_reuse"):
            chosen = [rng.choice(words) for _ in blanks]
        else:
            chosen = rng.sample(words, min(len(blanks), len(words)))
        return {
            "type": "word_bank",
            "blanks": {str(n): w for n, w in zip(blanks, chosen, strict=False)},
        }
    raise ValueError(f"unknown question type {kind!r}")


class _Session:
    """One PC's conversation with the master, with timing and light retries for 5xx."""

    def __init__(self, client: httpx.AsyncClient, run: StudentRun) -> None:
        self.client = client
        self.run = run

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        for attempt in range(3):
            started = time.perf_counter()
            response = await self.client.request(method, PORTAL + path, json=body)
            elapsed = (time.perf_counter() - started) * 1000
            self.run.requests += 1
            self.run.slowest_ms = max(self.run.slowest_ms, elapsed)
            kind = f"{method} {'/answers/{id}' if path.startswith('/answers/') else path}"
            self.run.latencies.setdefault(kind, []).append(elapsed)
            if response.status_code not in RETRYABLE_STATUSES or attempt == 2:
                return response
            await asyncio.sleep(0.05 * (attempt + 1))
        raise AssertionError("unreachable")

    def expect(self, response: httpx.Response, what: str) -> dict[str, Any] | None:
        if response.status_code != 200:
            self.run.errors.append(f"{what}: {response.status_code} {response.text[:120]}")
            return None
        return response.json()


async def run_student(
    client: httpx.AsyncClient,
    seat: int,
    behaviour: Behaviour,
    choose: AnswerChooser,
    *,
    pause: Callable[[], Any] | None = None,
    credentials: tuple[str, str] | None = None,
) -> StudentRun:
    """One student from Start to Submit (or to walking away). `pause` (optional) is awaited
    between answers, so a test can interleave events such as a master restart, or a load test
    can add thinking time. With `credentials` (student ID, exam password) the student signs in
    at the PC themselves; without, the proctor has checked them in."""
    run = StudentRun(seat=seat, behaviour=behaviour)
    session = _Session(client, run)
    if credentials is not None:
        student_id, password = credentials
        signed = session.expect(
            await session.call(
                "POST", "/sign-in", {"student_id": student_id, "password": password}
            ),
            "sign-in",
        )
        if signed is None:
            return run
    status = session.expect(await session.call("GET", "/status"), "status")
    if status is None:
        return run
    run.student_id = status.get("student_id") or ""
    if (
        status["state"] == "checked_in"
        and session.expect(await session.call("POST", "/start"), "start") is None
    ):
        return run
    paper = session.expect(await session.call("GET", "/exam"), "exam")
    if paper is None:
        return run
    questions = paper["questions"]
    run.questions = len(questions)
    seq = paper["last_seq"]
    run.saved = {qid: saved["answer"] for qid, saved in paper["answers"].items()}

    async def save(question_id: str, answer: dict[str, Any], number: int) -> str:
        reply = session.expect(
            await session.call("PUT", f"/answers/{question_id}", {"seq": number, "answer": answer}),
            f"answer {question_id}",
        )
        return reply["signal"] if reply else "error"

    todo = questions if behaviour is Behaviour.SUBMIT else questions[: max(1, len(questions) // 2)]
    for question in todo:
        if question["id"] in run.saved:
            continue  # answered before a restart: the paper brought it back
        seq += 1
        answer = choose(question)
        if await save(question["id"], answer, seq) == "saved":
            run.saved[question["id"]] = answer
        if pause is not None:
            await pause()

    if todo:  # change the first answer, then replay the old write: the master must ignore it
        first = todo[0]
        seq += 1
        changed = choose(first)
        if await save(first["id"], changed, seq) == "saved":
            run.saved[first["id"]] = changed
        if await save(first["id"], changed, seq - 1) == "stale":
            run.stale_ignored += 1
        else:
            run.errors.append("an older write was not ignored")
        await save(first["id"], changed, seq)  # the same write again: safe to retry

    if behaviour is Behaviour.SUBMIT:
        for _ in range(2):  # submitting twice must be harmless
            done = session.expect(await session.call("POST", "/submit"), "submit")
            if done and done["state"] != "submitted":
                run.errors.append(f"submit left the state {done['state']!r}")
    final = session.expect(await session.call("GET", "/status"), "final status")
    run.final_state = final["state"] if final else ""
    return run


# ---- the command-line runner (a real master over the lab network) --------------------------


async def simulate(
    portal_url: str,
    pcs: Mapping[int, str],
    *,
    abandon: int,
    seed: int,
    timeout: float = 10.0,
    ca: str | None = None,
) -> list[StudentRun]:
    """Every listed PC at once. The proctor has opened the wave and checked students in."""
    rng = random.Random(seed)  # noqa: S311 - simulated answers, not security
    seats = sorted(pcs)
    walk_away = set(rng.sample(seats, min(abandon, len(seats))))

    async def one(seat: int) -> StudentRun:
        verify = ssl.create_default_context(cafile=ca) if ca else True  # our CA signs masters
        transport = httpx.AsyncHTTPTransport(local_address=pcs[seat], retries=1, verify=verify)
        async with httpx.AsyncClient(
            base_url=portal_url, transport=transport, timeout=timeout
        ) as client:
            behaviour = Behaviour.ABANDON if seat in walk_away else Behaviour.SUBMIT
            seat_rng = random.Random(f"{seed}:{seat}")  # noqa: S311
            try:
                return await run_student(
                    client, seat, behaviour, lambda q: random_answer(q, seat_rng)
                )
            except httpx.HTTPError as exc:
                return StudentRun(seat=seat, behaviour=behaviour, errors=[f"network: {exc}"])

    return list(await asyncio.gather(*(one(seat) for seat in seats)))


def report(runs: list[StudentRun]) -> str:
    header = ("seat", "student", "plan", "state", "saved", "req", "slowest")
    lines = ["{:>4}  {:<10} {:<8} {:<18} {:>5} {:>4} {:>8}  problems".format(*header)]
    for r in sorted(runs, key=lambda r: r.seat):
        lines.append(
            f"{r.seat:>4}  {r.student_id:<10} {r.behaviour.value:<8} {r.final_state or '-':<18} "
            f"{len(r.saved):>5} {r.requests:>4} {r.slowest_ms:>6.0f}ms  "
            f"{'; '.join(r.errors) or '-'}"
        )
    failed = [r for r in runs if not r.ok]
    lines.append(
        f"\n{len(runs)} PCs, {sum(r.requests for r in runs)} requests, "
        f"slowest {max((r.slowest_ms for r in runs), default=0):.0f} ms, "
        f"{len(failed)} with problems"
    )
    return "\n".join(lines)
