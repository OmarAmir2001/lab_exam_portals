"""Break-it checklist, student side: things a student at a lab PC (or with a laptop on the lab
network) might try against the master. Each test is one attempt; docs/BREAK_IT.md lists them
with the PC-side attempts, which need a real lab PC."""

from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.web.portal_app import create_portal_app

from tests.master.conftest import DURATION, SEAT_ADDRESSES, client_for, make_package


async def _two_students_writing(env):
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    exam = ExamService(env.runtime)
    await exam.open_wave(package_id, 1, sealed.codes[1])
    await exam.check_in(package_id, "s1", 1)
    await exam.check_in(package_id, "s2", 2)
    app = create_portal_app(env.runtime)
    pcs = {seat: client_for(app, SEAT_ADDRESSES[seat]) for seat in (1, 2)}
    for pc in pcs.values():
        await pc.post("/api/portal/start")
    papers = {seat: (await pc.get("/api/portal/exam")).json() for seat, pc in pcs.items()}
    return pcs, papers


def _any_answer(question: dict) -> dict:
    if question["type"] == "mcq":
        return {"type": "mcq", "selected_option_ids": [question["options"][0]["id"]]}
    return {"type": "true_false", "value": True}


async def test_a_forwarded_address_header_does_not_make_a_pc_another_seat(env) -> None:
    pcs, _ = await _two_students_writing(env)
    for header in ("X-Forwarded-For", "X-Real-IP", "Forwarded"):
        value = SEAT_ADDRESSES[2] if header != "Forwarded" else f"for={SEAT_ADDRESSES[2]}"
        status = (await pcs[1].get("/api/portal/status", headers={header: value})).json()
        assert (status["seat"], status["student_id"]) == (1, "s1"), header


async def test_the_paper_carries_no_answer_keys(env) -> None:
    _, papers = await _two_students_writing(env)
    text = str(papers[1]).lower()
    for leak in ("correct", "key", "blanks_key", "answer_key"):
        assert leak not in text, leak


async def test_answering_a_question_from_someone_elses_paper_is_refused(env) -> None:
    pcs, papers = await _two_students_writing(env)
    mine = {q["id"] for q in papers[1]["questions"]}
    pool = {"m0", "m1", "m2", "m3", "t0", "t1", "t2"}  # the test package's pool (conftest)
    elsewhere = sorted(pool - mine)[0]  # in the package, not on this student's paper
    reply = await pcs[1].put(
        f"/api/portal/answers/{elsewhere}",
        json={"seq": 1, "answer": {"type": "true_false", "value": True}},
    )
    assert reply.status_code == 404 and reply.json()["signal"] == "unknown_question"
    q = papers[1]["questions"][0]
    other = papers[2]["questions"][0]
    if q["type"] == "mcq" and other["type"] == "mcq" and q["id"] != other["id"]:
        foreign = {"type": "mcq", "selected_option_ids": [other["options"][0]["id"]]}
        reply = await pcs[1].put(
            f"/api/portal/answers/{q['id']}", json={"seq": 2, "answer": foreign}
        )
        assert reply.status_code == 422 and reply.json()["signal"] == "invalid_answer"


async def test_changing_answers_after_submitting_or_after_time_is_refused(env) -> None:
    pcs, papers = await _two_students_writing(env)
    q1 = papers[1]["questions"][0]
    await pcs[1].post("/api/portal/submit")
    after_submit = await pcs[1].put(
        f"/api/portal/answers/{q1['id']}", json={"seq": 5, "answer": _any_answer(q1)}
    )
    assert after_submit.status_code == 409

    # seat 2 "edits the kiosk's timer" and keeps writing: the master decides, not the PC
    q2 = papers[2]["questions"][0]
    env.clock.advance(DURATION + env.settings.GRACE_SECONDS + 1)
    late = await pcs[2].put(
        f"/api/portal/answers/{q2['id']}", json={"seq": 1, "answer": _any_answer(q2)}
    )
    assert late.status_code == 409 and late.json()["signal"] == "time_up"
    assert (await pcs[2].get("/api/portal/status")).json()["state"] == "locked_by_timeout"
    saved = await pcs[2].get("/api/portal/exam")
    assert saved.status_code == 409  # the paper is closed too


async def test_an_oversized_or_malformed_answer_is_refused_without_harm(env) -> None:
    pcs, papers = await _two_students_writing(env)
    q = papers[1]["questions"][0]
    big = {"seq": 1, "answer": {"type": "mcq", "selected_option_ids": ["x" * 40_000]}}
    assert (await pcs[1].put(f"/api/portal/answers/{q['id']}", json=big)).status_code == 422
    garbage = await pcs[1].put(
        f"/api/portal/answers/{q['id']}",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert garbage.status_code == 422
    assert (await pcs[1].get("/api/portal/status")).json()["state"] == "started"  # still fine
