"""Lab PCs without a hand-edited file: new PCs on the lab network wait for approval; the proctor
gives them seats, takes broken ones out of service; an old lab.yaml is imported once."""

import asyncio
from pathlib import Path

import pytest
from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.controllers.pcs import PcService
from master.enums import EventKind, PcStatus
from master.lab_config import LabPcs
from master.models import tables as t
from master.signals import Signal, SignalError
from master.web.admin_app import create_admin_app
from master.web.portal_app import create_portal_app
from sqlalchemy import func, select

from tests.master.conftest import (
    LAB_ID,
    PROCTOR,
    SEAT_ADDRESSES,
    T0,
    FakeClock,
    client_for,
    make_package,
    make_settings,
    migrate,
    runtime_for,
)
from tests.master.test_admin import CSRF

NEW_PC = "10.0.0.50"
LAPTOP = "192.168.1.7"  # not on the lab network


@pytest.fixture
async def lab(tmp_path: Path):
    """A master whose lab network is 10.0.0.0/24, with the conftest seats (1-3) imported."""
    settings = make_settings(tmp_path, PC_NETWORKS=["10.0.0.0/24"])
    await asyncio.to_thread(migrate, settings)
    runtime = runtime_for(settings, FakeClock(T0))
    await PcService(runtime).load()
    yield runtime
    await runtime.db.close()


async def _status(runtime, address: str):
    response = await client_for(create_portal_app(runtime), address).get("/api/portal/status")
    return response.status_code, response.json()


async def test_a_new_pc_on_the_lab_network_waits_for_approval(lab) -> None:
    assert await _status(lab, NEW_PC) == (403, {"signal": "pc_pending"})
    assert await _status(lab, NEW_PC) == (403, {"signal": "pc_pending"})  # recorded once
    async with lab.db.reader() as session:
        pc = await session.get(t.Pc, NEW_PC)
        seen = await session.scalar(
            select(func.count()).select_from(t.Event).where(t.Event.kind == EventKind.PC_SEEN)
        )
    assert (pc.status, pc.seat, seen) == (PcStatus.PENDING, None, 1)

    service = PcService(lab)
    assert service.next_free_seat() == 4  # seats 1-3 are taken
    await service.approve(NEW_PC, 4)
    code, status = await _status(lab, NEW_PC)
    assert (code, status["seat"]) == (200, 4)


async def test_a_pc_off_the_lab_network_is_refused_and_not_recorded(lab) -> None:
    assert await _status(lab, LAPTOP) == (403, {"signal": "wrong_seat"})
    async with lab.db.reader() as session:
        assert await session.get(t.Pc, LAPTOP) is None


async def test_out_of_service_pcs_get_nothing_and_can_come_back(lab) -> None:
    service = PcService(lab)
    await service.set_status(SEAT_ADDRESSES[2], PcStatus.OUT_OF_SERVICE)
    assert await _status(lab, SEAT_ADDRESSES[2]) == (403, {"signal": "pc_out_of_service"})
    assert 2 not in lab.lab.seats  # check-in won't put anyone there
    await service.set_status(SEAT_ADDRESSES[2], PcStatus.ACTIVE)
    assert (await _status(lab, SEAT_ADDRESSES[2]))[0] == 200


async def test_seats_are_unique_and_a_pc_in_use_cannot_be_pulled(lab) -> None:
    service = PcService(lab)
    await _status(lab, NEW_PC)
    with pytest.raises(SignalError) as taken:
        await service.approve(NEW_PC, 1)
    assert taken.value.signal is Signal.SEAT_IN_USE

    sealed = make_package()
    package_id = (await PackageImporter(lab).import_package(sealed.data)).package_id
    exam = ExamService(lab)
    await exam.open_wave(package_id, 1, sealed.codes[1])
    await exam.check_in(package_id, "s1", 1)
    for change in (
        service.set_status(SEAT_ADDRESSES[1], PcStatus.OUT_OF_SERVICE),
        service.set_seat(SEAT_ADDRESSES[1], 9),
        service.remove(SEAT_ADDRESSES[1]),
    ):
        with pytest.raises(SignalError) as busy:
            await change
        assert busy.value.signal is Signal.SEAT_TAKEN and "s1" in busy.value.detail


async def test_an_old_lab_yaml_is_imported_once(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)  # writes lab.yaml with seats 1-3
    await asyncio.to_thread(migrate, settings)
    runtime = runtime_for(settings, FakeClock(T0))
    runtime.lab = LabPcs(LAB_ID)  # as in production: nothing in memory, the file on disk
    await PcService(runtime).load()
    assert runtime.lab.seats == {
        s: __import__("ipaddress").ip_address(a) for s, a in SEAT_ADDRESSES.items()
    }
    settings.LAB_CONFIG_PATH.write_text(f"lab_id: {LAB_ID}\nseats:\n  1: 10.0.0.99\n")
    await PcService(runtime).load()  # the table isn't empty any more: the file is ignored
    assert 3 in runtime.lab.seats
    await runtime.db.close()


async def test_the_proctor_manages_pcs_on_the_lab_pcs_page(lab) -> None:
    await _status(lab, NEW_PC)
    proctor = client_for(create_admin_app(lab), PROCTOR)
    page = await proctor.get("/pcs")
    assert page.status_code == 200 and NEW_PC in page.text and "Waiting for approval" in page.text
    token = CSRF.search(page.text)[1]
    approved = await proctor.post(
        "/pcs/approve", data={"csrf_token": token, "address": NEW_PC, "seat": "4"}
    )
    assert approved.status_code == 303 and approved.headers["location"] == "/pcs?done=ok"
    assert lab.lab.seat_for(NEW_PC) == 4
    broken = await proctor.post(
        "/pcs/status",
        data={"csrf_token": token, "address": NEW_PC, "status": "out_of_service"},
    )
    assert broken.status_code == 303 and lab.lab.status_of(NEW_PC) is PcStatus.OUT_OF_SERVICE
    gone = await proctor.post("/pcs/remove", data={"csrf_token": token, "address": NEW_PC})
    assert gone.status_code == 303 and lab.lab.status_of(NEW_PC) is None
    clash = await proctor.post(
        "/pcs/seat", data={"csrf_token": token, "address": SEAT_ADDRESSES[2], "seat": "1"}
    )
    assert clash.status_code == 400 and "Another PC already has that seat number" in clash.text
