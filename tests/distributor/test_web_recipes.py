import re

from tests.distributor.helpers import add_doctor, sample_upload, signed_in
from tests.distributor.test_web_banks import UPLOAD_ID, _upload

RECIPE_ID = re.compile(r"/recipes/([0-9a-f-]{36})")


def _form(doctor, name: str, rules: list[tuple[str, str, str, str]]) -> dict:
    data: dict = {"csrf_token": doctor.csrf, "name": name}
    for key, index in (
        ("rule_type", 0),
        ("rule_chapter", 1),
        ("rule_difficulty", 2),
        ("rule_count", 3),
    ):
        data[key] = [r[index] for r in rules]
    return data


async def _bank(doctor) -> None:
    response = await _upload(doctor, sample_upload(per_chapter=12))
    upload_id = UPLOAD_ID.search(response.headers["location"])[1]
    await doctor.client.post(
        f"/subjects/CS101/uploads/{upload_id}/approve", data={"csrf_token": doctor.csrf}
    )


async def test_recipe_save_check_approve_lock(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    await _bank(doctor)

    rules = [("mcq", "", "", "4"), ("true_false", "1", "", "1"), ("", "", "", "")]
    saved = await doctor.client.post(
        "/subjects/CS101/recipes", data=_form(doctor, "Midterm", rules)
    )
    assert saved.status_code == 303
    recipe_id = RECIPE_ID.search(saved.headers["location"])[1]
    page = await doctor.client.get(saved.headers["location"])
    assert "Recipe saved" in page.text and "Check against the current bank" in page.text

    check = await doctor.client.post(
        "/subjects/CS101/recipes/check",
        data=_form(doctor, "x", rules),
        headers={"X-CSRF-Token": doctor.csrf, "HX-Request": "true"},
    )
    assert check.status_code == 200 and "<html" not in check.text  # a fragment for HTMX

    approve = await doctor.client.post(
        f"/subjects/CS101/recipes/{recipe_id}/approve", data={"csrf_token": doctor.csrf}
    )
    assert approve.status_code == 303
    edit = await doctor.client.post(
        "/subjects/CS101/recipes",
        data={**_form(doctor, "Midterm", rules), "recipe_id": recipe_id},
    )
    assert edit.status_code == 409 and "cannot be changed" in edit.text


async def test_recipe_errors_are_shown_on_the_form(db, settings) -> None:
    await add_doctor(db, settings, "dr.amal", "CS101")
    doctor = await signed_in(db, settings, "dr.amal")
    bad = await doctor.client.post(
        "/subjects/CS101/recipes", data=_form(doctor, "Bad", [("mcq", "", "", "0")])
    )
    assert bad.status_code == 422 and 'aria-invalid="true"' in bad.text

    await _bank(doctor)
    thin = await doctor.client.post(
        "/subjects/CS101/recipes", data=_form(doctor, "Too many", [("word_bank", "1", "", "40")])
    )
    recipe_id = RECIPE_ID.search(thin.headers["location"])[1]
    page = await doctor.client.get(thin.headers["location"])
    assert "Not enough questions" in page.text
    refused = await doctor.client.post(
        f"/subjects/CS101/recipes/{recipe_id}/approve", data={"csrf_token": doctor.csrf}
    )
    assert refused.status_code == 400

    duplicate = await doctor.client.post(
        "/subjects/CS101/recipes", data=_form(doctor, "Too many", [("mcq", "", "", "1")])
    )
    assert duplicate.status_code == 409
