"""lab.yaml: which PC address is which seat. Seat count is per lab (22, 30, 48...), not a constant.

lab_id: lab-2305
seats:
  1: 10.23.5.11
  2: 10.23.5.12
"""

import ipaddress
from pathlib import Path
from typing import Self

import yaml
from exam_core.ids import LabId
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_SEATS = 200


class LabConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lab_id: LabId
    seats: dict[int, ipaddress.IPv4Address | ipaddress.IPv6Address] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if any(not 1 <= s <= MAX_SEATS for s in self.seats):
            raise ValueError(f"seat numbers run from 1 to {MAX_SEATS}")
        if len(set(self.seats.values())) != len(self.seats):
            raise ValueError("two seats share one PC address")
        return self

    def seat_for(self, address: str | None) -> int | None:
        if address is None:
            return None
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return None
        return next((seat for seat, a in self.seats.items() if a == ip), None)


def load_lab_config(path: Path, expected_lab_id: str) -> LabConfig:
    config = LabConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if config.lab_id != expected_lab_id:
        raise ValueError(f"{path} is for lab {config.lab_id}, this master is {expected_lab_id}")
    return config
