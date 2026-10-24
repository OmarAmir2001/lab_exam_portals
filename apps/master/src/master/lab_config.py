"""The lab's PCs: which address is which seat.

PCs are managed on the proctor screen (Lab PCs): a PC on the lab network (MASTER_PC_NETWORKS)
shows up as pending when its kiosk first opens, and the proctor or IT approves it with a seat
number. The database (table `pcs`) is the record; `LabPcs` is its in-memory copy, which the
portal reads on every request. An old `lab.yaml` (MASTER_LAB_CONFIG_PATH) is imported once, on
the first start with an empty table.

lab.yaml (legacy):
    lab_id: lab-2305
    seats:
      1: 10.23.5.11
"""

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Self

import yaml
from exam_core.ids import LabId
from pydantic import BaseModel, ConfigDict, Field, model_validator

from master.enums import PcStatus

MAX_SEATS = 200
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class LabConfig(BaseModel):
    """A legacy lab.yaml, only read to import its seats."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lab_id: LabId
    seats: dict[int, IPAddress] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if any(not 1 <= s <= MAX_SEATS for s in self.seats):
            raise ValueError(f"seat numbers run from 1 to {MAX_SEATS}")
        if len(set(self.seats.values())) != len(self.seats):
            raise ValueError("two seats share one PC address")
        return self


def load_lab_config(path: Path, expected_lab_id: str) -> LabConfig:
    config = LabConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if config.lab_id != expected_lab_id:
        raise ValueError(f"{path} is for lab {config.lab_id}, this master is {expected_lab_id}")
    return config


def parse_address(address: str | None) -> IPAddress | None:
    if address is None:
        return None
    try:
        return ipaddress.ip_address(address)
    except ValueError:
        return None


@dataclass
class PcRecord:
    address: IPAddress
    seat: int | None
    status: PcStatus


@dataclass
class LabPcs:
    """In-memory copy of the `pcs` table (one process owns it; changes go through PcService)."""

    lab_id: str
    networks: tuple[IPNetwork, ...] = ()
    pcs: dict[IPAddress, PcRecord] = field(default_factory=dict)
    last_seen: dict[IPAddress, datetime] = field(default_factory=dict)

    @classmethod
    def from_seats(
        cls, lab_id: str, seats: dict[int, IPAddress], networks: Iterable[IPNetwork] = ()
    ) -> Self:
        lab = cls(lab_id, tuple(networks))
        lab.replace(PcRecord(a, s, PcStatus.ACTIVE) for s, a in seats.items())
        return lab

    def replace(self, records: Iterable[PcRecord]) -> None:
        self.pcs = {r.address: r for r in records}

    @property
    def seats(self) -> dict[int, IPAddress]:
        """Approved PCs: seat number -> address (what check-in and the screens use)."""
        return {
            r.seat: r.address
            for r in self.pcs.values()
            if r.status is PcStatus.ACTIVE and r.seat is not None
        }

    def seat_for(self, address: str | None) -> int | None:
        ip = parse_address(address)
        record = self.pcs.get(ip) if ip is not None else None
        if record is None or record.status is not PcStatus.ACTIVE:
            return None
        return record.seat

    def status_of(self, address: str | None) -> PcStatus | None:
        ip = parse_address(address)
        record = self.pcs.get(ip) if ip is not None else None
        return record.status if record else None

    def on_lab_network(self, address: str | None) -> bool:
        ip = parse_address(address)
        return ip is not None and any(ip in net for net in self.networks)

    def seen(self, address: str | None, now: datetime) -> None:
        ip = parse_address(address)
        if ip is not None:
            self.last_seen[ip] = now
