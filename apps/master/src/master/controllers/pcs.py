"""Lab PCs on the proctor screen: approve a newly seen PC with a seat number, change its seat,
take it out of service, bring it back, remove it.

A student's own laptop on the lab network must not become an exam PC by itself: new PCs wait
for approval. Changes that would pull a PC out from under a student who is checked in or
writing are refused (move the student first).
"""

from master.enums import EventKind, PcStatus
from master.lab_config import MAX_SEATS, LabPcs, PcRecord, load_lab_config, parse_address
from master.models import tables as t
from master.models.repositories import EventRepo, PcRepo, SessionRepo
from master.runtime import Runtime
from master.signals import Signal, SignalError


class PcService:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime

    @property
    def lab(self) -> LabPcs:
        return self.rt.lab

    async def load(self) -> None:
        """At start: read the PCs; on the very first start, import an old lab.yaml if given
        (or seats the runtime was built with), so upgrading loses nothing."""
        async with self.rt.db.writer() as session, session.begin():
            repo = PcRepo(session)
            rows = await repo.all()
            if not rows:
                seats = dict(self.lab.seats)
                path = self.rt.settings.LAB_CONFIG_PATH
                if not seats and path is not None and path.is_file():
                    seats = dict(load_lab_config(path, self.rt.settings.LAB_ID).seats)
                now = self.rt.clock.now()
                for seat, address in sorted(seats.items()):
                    session.add(
                        t.Pc(
                            address=str(address),
                            seat=seat,
                            status=PcStatus.ACTIVE,
                            first_seen=now,
                            changed_at=now,
                        )
                    )
                if seats:
                    await EventRepo(session).record(
                        now, EventKind.PC_APPROVED, imported_from_lab_yaml=len(seats)
                    )
                await session.flush()
                rows = await repo.all()
            self._refresh(rows)

    async def note_unknown(self, address: str) -> PcStatus | None:
        """The portal saw an address it doesn't know. On the lab network: record it as pending
        (once). Returns its status, or None if it isn't on the lab network."""
        if not self.lab.on_lab_network(address):
            return None
        ip = parse_address(address)
        if ip is None:
            return None
        async with self.rt.db.writer() as session, session.begin():
            now = self.rt.clock.now()
            if await PcRepo(session).add_pending(str(ip), now):
                await EventRepo(session).record(now, EventKind.PC_SEEN, address=str(ip))
            rows = await PcRepo(session).all()
        self._refresh(rows)
        return self.lab.status_of(address)

    async def approve(self, address: str, seat: int) -> None:
        await self._change(address, seat=seat, status=PcStatus.ACTIVE, kind=EventKind.PC_APPROVED)

    async def set_seat(self, address: str, seat: int) -> None:
        await self._change(address, seat=seat, kind=EventKind.PC_CHANGED)

    async def set_status(self, address: str, status: PcStatus) -> None:
        if status is PcStatus.PENDING:
            raise SignalError(Signal.FORBIDDEN, "a PC can't be sent back to pending")
        await self._change(address, status=status, kind=EventKind.PC_CHANGED)

    async def remove(self, address: str) -> None:
        async with self.rt.db.writer() as session, session.begin():
            pc = await PcRepo(session).get(address)
            if pc is None:
                raise SignalError(Signal.NOT_FOUND)
            await self._refuse_if_in_use(session, pc)
            await session.delete(pc)
            await EventRepo(session).record(
                self.rt.clock.now(), EventKind.PC_REMOVED, address=address, seat=pc.seat
            )
            await session.flush()
            rows = await PcRepo(session).all()
        self._refresh(rows)

    def next_free_seat(self) -> int:
        used = {r.seat for r in self.lab.pcs.values() if r.seat is not None}
        return next(n for n in range(1, MAX_SEATS + 2) if n not in used)

    async def _change(
        self,
        address: str,
        *,
        kind: EventKind,
        seat: int | None = None,
        status: PcStatus | None = None,
    ) -> None:
        if seat is not None and not 1 <= seat <= MAX_SEATS:
            raise SignalError(Signal.UNKNOWN_SEAT, f"seat numbers run from 1 to {MAX_SEATS}")
        async with self.rt.db.writer() as session, session.begin():
            repo = PcRepo(session)
            pc = await repo.get(address)
            if pc is None:
                raise SignalError(Signal.NOT_FOUND)
            moving = seat is not None and seat != pc.seat
            leaving = status is not None and status is not PcStatus.ACTIVE
            if (moving or leaving) and pc.seat is not None:
                await self._refuse_if_in_use(session, pc)
            if seat is not None and moving:
                other = await repo.by_seat(seat)
                if other is not None:
                    raise SignalError(Signal.SEAT_IN_USE, f"seat {seat} is PC {other.address}")
                pc.seat = seat
            if status is not None:
                pc.status = status
            if pc.status is PcStatus.ACTIVE and pc.seat is None:
                raise SignalError(Signal.UNKNOWN_SEAT, "give the PC a seat number")
            pc.changed_at = self.rt.clock.now()
            await EventRepo(session).record(
                pc.changed_at, kind, address=address, seat=pc.seat, status=pc.status.value
            )
            await session.flush()
            rows = await repo.all()
        self._refresh(rows)

    async def _refuse_if_in_use(self, session, pc: t.Pc) -> None:  # type: ignore[no-untyped-def]
        if pc.seat is None:
            return
        active = await SessionRepo(session).active_at_seat(pc.seat)
        if active is not None:
            raise SignalError(
                Signal.SEAT_TAKEN,
                f"student {active.student_id} is on seat {pc.seat}: "
                "move them to another seat first",
            )

    def _refresh(self, rows: list[t.Pc]) -> None:
        records = []
        for row in rows:
            ip = parse_address(row.address)
            if ip is not None:
                records.append(PcRecord(ip, row.seat, row.status))
        self.lab.replace(records)
