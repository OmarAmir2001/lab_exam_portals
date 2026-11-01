"""The coordinator's web console: access, people, subjects, labs, the exam flow, audit."""

import io
import re
from pathlib import Path

import pytest
from distributor.controllers.admin import AdminError, parse_chapters
from distributor.enums import AuditAction, UserRole
from distributor.models import tables as t
from exam_core.keys import KeyRole, generate_key_bundle
from exam_tools import keygen
from sqlalchemy import func, select

from tests.distributor.conftest import csrf_from
from tests.distributor.helpers import PASSWORD, add_doctor, roster_xlsx, sample_upload, signed_in
from tests.distributor.test_web_banks import UPLOAD_ID, _upload


async def _admin(db, settings, username: str = "coordinator", *, confirmed: bool = True):
    """A signed-in coordinator; by default with the password already re-confirmed, so tests of
    sensitive actions don't each go through the prompt (test_web_confirm covers the prompt)."""
    from distributor.controllers.auth import AuthController
    from distributor.security import Passwords

    async with db.sessionmaker() as session:
        await AuthController(session, settings, Passwords(settings)).create_user(
            username, "Exam Coordinator", PASSWORD, UserRole.ADMIN
        )
    admin = await signed_in(db, settings, username)
    if confirmed:
        response = await admin.client.post(
            "/confirm-password", data={"csrf_token": admin.csrf, "password": PASSWORD}
        )
        assert response.status_code == 303, response.text
    return admin


def _flash(response) -> str:
    return response.headers.get("location", "")


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1-4", [1, 2, 3, 4]), ("1-3, 5", [1, 2, 3, 5]), ("2,2,1", [1, 2])],
)
def test_parse_chapters(text, expected) -> None:
    assert parse_chapters(text) == expected


@pytest.mark.parametrize("bad", ["", "a", "0-3", "5-2", "1-120"])
def test_parse_chapters_rejects(bad) -> None:
    with pytest.raises(AdminError):
        parse_chapters(bad)


async def test_only_coordinators_see_the_console(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    for path in ("/admin", "/admin/users", "/admin/labs", "/admin/exams", "/admin/audit"):
        assert (await doctor.client.get(path)).status_code == 404
    page = await doctor.client.get("/subjects")
    assert "Admin console" not in page.text
    admin = await _admin(db, settings)
    overview = await admin.client.get("/admin")
    assert overview.status_code == 200 and "Exams published" in overview.text
    assert "/admin/users" not in page.text  # the doctor's sidebar has no admin sections


async def test_people_create_deactivate_reset(db, settings) -> None:
    admin = await _admin(db, settings)
    bad = await admin.client.post(
        "/admin/users",
        data={
            "csrf_token": admin.csrf,
            "username": "Bad Name!",
            "display_name": "X",
            "role": "doctor",
            "password": PASSWORD,
        },
    )
    assert bad.status_code == 400 and "lower-case" in bad.text
    created = await admin.client.post(
        "/admin/users",
        data={
            "csrf_token": admin.csrf,
            "username": "dr.new",
            "display_name": "Dr New",
            "role": "doctor",
            "password": PASSWORD,
        },
    )
    assert "done=user_created" in _flash(created)
    again = await admin.client.post(
        "/admin/users",
        data={
            "csrf_token": admin.csrf,
            "username": "dr.new",
            "display_name": "Dr New",
            "role": "doctor",
            "password": PASSWORD,
        },
    )
    assert again.status_code == 400 and "taken" in again.text

    doctor = await signed_in(db, settings, "dr.new")
    async with db.sessionmaker() as session:
        new_id = (await session.scalar(select(t.User).where(t.User.username == "dr.new"))).id
        admin_id = (await session.scalar(select(t.User).where(t.User.username == "coordinator"))).id
    await admin.client.post(
        f"/admin/users/{new_id}/active", data={"csrf_token": admin.csrf, "active": "false"}
    )
    assert (await doctor.client.get("/subjects")).status_code == 303  # signed out at once
    login = await (await signed_in(db, settings, "coordinator")).client.post(
        "/login", data={"username": "dr.new", "password": PASSWORD}
    )
    assert login.status_code == 401
    self_off = await admin.client.post(
        f"/admin/users/{admin_id}/active", data={"csrf_token": admin.csrf, "active": "false"}
    )
    assert self_off.status_code == 400 and "your own account" in self_off.text

    await admin.client.post(
        f"/admin/users/{new_id}/active", data={"csrf_token": admin.csrf, "active": "true"}
    )
    reset = await admin.client.post(
        f"/admin/users/{new_id}/password",
        data={"csrf_token": admin.csrf, "password": "a brand new password"},
    )
    assert "done=password_reset" in _flash(reset)


async def test_subjects_and_owners(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal")
    admin = await _admin(db, settings)
    bad = await admin.client.post(
        "/admin/subjects",
        data={"csrf_token": admin.csrf, "code": "CS 101", "title": "x", "chapters": "1-4"},
    )
    assert bad.status_code == 400
    ok = await admin.client.post(
        "/admin/subjects",
        data={
            "csrf_token": admin.csrf,
            "code": "OS202",
            "title": "Operating Systems",
            "chapters": "1-3, 5",
        },
    )
    assert "done=subject_created" in _flash(ok)
    await admin.client.post(
        "/admin/subjects/OS202/owners",
        data={"csrf_token": admin.csrf, "username": "dr.amal", "action": "add"},
    )
    doctor = await signed_in(db, settings, "dr.amal")
    assert "OS202" in (await doctor.client.get("/subjects")).text
    await admin.client.post(
        "/admin/subjects/OS202/owners",
        data={"csrf_token": admin.csrf, "username": "dr.amal", "action": "remove"},
    )
    assert (await doctor.client.get("/subjects/OS202")).status_code == 404


async def test_labs_enroll_by_fingerprint(db, settings, tmp_path: Path) -> None:
    admin = await _admin(db, settings)
    await admin.client.post(
        "/admin/labs",
        data={"csrf_token": admin.csrf, "lab_id": "lab-9", "name": "Lab 9", "seats": "4"},
    )
    keys = generate_key_bundle(KeyRole.LAB_MASTER, "lab-9").public()
    files = {"bundle": ("public.json", keys.model_dump_json().encode(), "application/json")}
    wrong = await admin.client.post(
        "/admin/labs/lab-9/enroll",
        files=files,
        data={
            "csrf_token": admin.csrf,
            "signing_fingerprint": keys.encryption_fingerprint,
            "encryption_fingerprint": keys.signing_fingerprint,
        },
    )
    assert wrong.status_code == 400 and "do not match" in wrong.text
    other = generate_key_bundle(KeyRole.LAB_MASTER, "lab-8").public()
    mismatch = await admin.client.post(
        "/admin/labs/lab-9/enroll",
        files={"bundle": ("p.json", other.model_dump_json().encode(), "application/json")},
        data={
            "csrf_token": admin.csrf,
            "signing_fingerprint": other.signing_fingerprint,
            "encryption_fingerprint": other.encryption_fingerprint,
        },
    )
    assert mismatch.status_code == 400 and "belongs to lab-8" in mismatch.text
    ok = await admin.client.post(
        "/admin/labs/lab-9/enroll",
        files=files,
        data={
            "csrf_token": admin.csrf,
            "signing_fingerprint": keys.signing_fingerprint.lower(),
            "encryption_fingerprint": keys.encryption_fingerprint,
        },
    )
    assert "done=lab_enrolled" in _flash(ok)
    page = await admin.client.get("/admin/labs")
    assert keys.signing_fingerprint in page.text and "Enrolled" in page.text

    removed = await admin.client.post("/admin/labs/lab-9/remove", data={"csrf_token": admin.csrf})
    assert "done=lab_deleted" in _flash(removed)  # never used in an exam: gone
    page = await admin.client.get("/admin/labs")
    assert "lab-9" not in page.text and "No labs yet" in page.text


async def test_a_removed_lab_is_listed_apart_and_can_be_restored(db, settings) -> None:
    from datetime import UTC, datetime

    admin = await _admin(db, settings)
    await admin.client.post(
        "/admin/labs",
        data={"csrf_token": admin.csrf, "lab_id": "lab-7", "name": "Old lab", "seats": "4"},
    )
    async with db.sessionmaker() as session, session.begin():  # as if removed after exams
        (await session.get(t.Lab, "lab-7")).removed_at = datetime.now(UTC)
    page = await admin.client.get("/admin/labs")
    assert "Removed labs" in page.text and "kept for its past exams" in page.text
    assert "/admin/labs/lab-7/remove" not in page.text
    exams = await admin.client.get("/admin/exams")
    assert "Old lab" not in exams.text  # not offered for a new exam
    restored = await admin.client.post("/admin/labs/lab-7/restore", data={"csrf_token": admin.csrf})
    assert "done=lab_restored" in _flash(restored)
    page = await admin.client.get("/admin/labs")
    assert "Removed labs" not in page.text and "/admin/labs/lab-7/remove" in page.text


async def test_exam_flow_through_the_console(db, settings, tmp_path: Path) -> None:
    keygen.generate_keys(KeyRole.DISTRIBUTOR, None, tmp_path / "dist")
    settings.DISTRIBUTOR_KEYS_PATH = tmp_path / "dist" / keygen.PRIVATE_KEYS_FILE
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    upload_id = UPLOAD_ID.search(
        (await _upload(doctor, sample_upload(per_chapter=12))).headers["location"]
    )[1]
    await doctor.client.post(
        f"/subjects/CS101/uploads/{upload_id}/approve", data={"csrf_token": doctor.csrf}
    )
    saved = await doctor.client.post(
        "/subjects/CS101/recipes",
        data={
            "csrf_token": doctor.csrf,
            "name": "Midterm",
            "rule_type": ["mcq"],
            "rule_chapter": [""],
            "rule_difficulty": [""],
            "rule_count": ["3"],
        },
    )
    recipe_id = re.search(r"/recipes/([0-9a-f-]{36})", saved.headers["location"])[1]
    await doctor.client.post(
        f"/subjects/CS101/recipes/{recipe_id}/approve", data={"csrf_token": doctor.csrf}
    )

    admin = await _admin(db, settings)
    await admin.client.post(
        "/admin/labs",
        data={"csrf_token": admin.csrf, "lab_id": "lab-1", "name": "Lab 1", "seats": "2"},
    )
    keys = generate_key_bundle(KeyRole.LAB_MASTER, "lab-1").public()
    await admin.client.post(
        "/admin/labs/lab-1/enroll",
        files={"bundle": ("p.json", keys.model_dump_json().encode(), "application/json")},
        data={
            "csrf_token": admin.csrf,
            "signing_fingerprint": keys.signing_fingerprint,
            "encryption_fingerprint": keys.encryption_fingerprint,
        },
    )

    created = await admin.client.post(
        "/admin/exams",
        data={
            "csrf_token": admin.csrf,
            "exam_id": "cs101-mid",
            "recipe_pick": "CS101::Midterm",
            "title": "CS101 Midterm",
            "minutes": "15",
            "valid_from": "2026-11-01T08:00",
            "valid_until": "2026-11-01T16:00",
            "labs": ["lab-1"],
        },
    )
    assert _flash(created).startswith("/admin/exams/cs101-mid?done=exam_created")
    async with db.sessionmaker() as session:
        exam = await session.get(t.Exam, "cs101-mid")
    assert exam.valid_from.utcoffset().total_seconds() == 0  # stored in UTC
    assert exam.valid_from.hour == 6  # 08:00 Cairo (UTC+2 in November) is 06:00 UTC

    roster = await admin.client.post(
        "/admin/exams/cs101-mid/roster",
        data={"csrf_token": admin.csrf, "lab_id": "lab-1"},
        files={
            "roster": (
                "r.xlsx",
                roster_xlsx(
                    [("2026001", "A", None), ("2026002", "B", None), ("2026003", "C", None)]
                ),
                "application/octet-stream",
            )
        },
    )
    assert "done=roster_imported" in _flash(roster)
    built = await admin.client.post("/admin/exams/cs101-mid/build", data={"csrf_token": admin.csrf})
    assert (
        built.status_code == 200
        and "Packages built" in built.text
        and "3 students in 2 wave(s)" in built.text
    )
    published = await admin.client.post(
        "/admin/exams/cs101-mid/publish", data={"csrf_token": admin.csrf}
    )
    assert "done=published" in _flash(published)

    detail = await admin.client.get("/admin/exams/cs101-mid")
    assert (
        "Show wave codes" in detail.text
        and re.search(r"[A-Z2-7]{4}-[A-Z2-7]{4}-", detail.text) is None
    )
    codes = await admin.client.post(
        "/admin/exams/cs101-mid/wave-codes", data={"csrf_token": admin.csrf}
    )
    assert len(re.findall(r"[A-Z2-7]{4}-[A-Z2-7]{4}-[A-Z2-7]{4}-[A-Z2-7]{4}", codes.text)) == 2
    assert codes.headers["cache-control"] == "no-store"
    passwords = await admin.client.post(
        "/admin/exams/cs101-mid/passwords", data={"csrf_token": admin.csrf}
    )
    template = await admin.client.get("/admin/roster-template.xlsx")
    assert template.status_code == 200 and "Download the roster template" in detail.text
    assert passwords.headers["content-type"].startswith("text/csv")
    assert passwords.headers["cache-control"] == "no-store"
    lines = passwords.content.decode("utf-8-sig").splitlines()
    assert lines[0] == "student_id,name,lab,wave,exam_password" and len(lines) == 4
    assert all(re.search(r",[A-Z2-9]{4}-[A-Z2-9]{4}$", line) for line in lines[1:])
    audit = await admin.client.get("/admin/audit")
    for action in (
        "exam created",
        "roster imported",
        "packages built",
        "packages published",
        "wave codes viewed",
        "student passwords viewed",
        "lab enrolled",
    ):
        assert action in audit.text


async def test_change_own_password(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal")
    doctor = await signed_in(db, settings, "dr.amal")
    page = await doctor.client.get("/account/password")
    token = csrf_from(page.text)
    wrong = await doctor.client.post(
        "/account/password",
        data={
            "csrf_token": token,
            "current": "nope-nope-nope",
            "new": "another long password",
            "repeat": "another long password",
        },
    )
    assert wrong.status_code == 400 and "current password is wrong" in wrong.text
    ok = await doctor.client.post(
        "/account/password",
        data={
            "csrf_token": token,
            "current": PASSWORD,
            "new": "another long password",
            "repeat": "another long password",
        },
    )
    assert ok.status_code == 200 and "Password changed" in ok.text
    _ = io


async def test_removing_a_doctor_signs_them_out_and_takes_them_off_their_subjects(
    db, settings
) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101", "IS201")
    doctor = await signed_in(db, settings, "dr.amal")
    admin = await _admin(db, settings)
    async with db.sessionmaker() as session:
        doctor_id = await session.scalar(select(t.User.id).where(t.User.username == "dr.amal"))
    removed = await admin.client.post(
        f"/admin/users/{doctor_id}/active", data={"csrf_token": admin.csrf, "active": "false"}
    )
    assert removed.status_code == 303
    assert (await doctor.client.get("/subjects")).status_code == 303  # signed out
    async with db.sessionmaker() as session:
        owned = await session.scalar(
            select(func.count())
            .select_from(t.SubjectOwner)
            .where(t.SubjectOwner.user_id == doctor_id)
        )
        entry = await session.scalar(
            select(t.AuditEntry)
            .where(t.AuditEntry.action == AuditAction.USER_UPDATED)
            .order_by(t.AuditEntry.id.desc())
        )
    assert owned == 0
    assert sorted(entry.details["subjects_removed"]) == ["CS101", "IS201"]
    page = await admin.client.get("/admin/users")
    assert "Restore access" in page.text and "Access removed" in page.text


async def test_proctors_get_labs_and_cannot_use_the_distributors_pages(db, settings) -> None:
    admin = await _admin(db, settings)
    await admin.client.post(
        "/admin/labs",
        data={"csrf_token": admin.csrf, "lab_id": "lab-7", "name": "Lab 7", "seats": "4"},
    )
    no_lab = await admin.client.post(
        "/admin/users",
        data={
            "csrf_token": admin.csrf,
            "username": "p.one",
            "display_name": "P One",
            "role": "proctor",
            "password": PASSWORD,
        },
    )
    assert no_lab.status_code == 400 and "tick the labs this proctor works in" in no_lab.text
    made = await admin.client.post(
        "/admin/users",
        data={
            "csrf_token": admin.csrf,
            "username": "p.one",
            "display_name": "P One",
            "role": "proctor",
            "password": PASSWORD,
            "labs": ["lab-7"],
        },
    )
    assert "done=proctor_created" in _flash(made)
    page = await admin.client.get("/admin/users")
    assert "Proctor" in page.text and "lab-7" in page.text

    from tests.distributor.test_web_auth import _client  # a plain, signed-out client

    client = await _client(db, settings)
    refused = await client.post("/login", data={"username": "p.one", "password": PASSWORD})
    assert refused.status_code == 403 and "sign in on your lab" in refused.text
