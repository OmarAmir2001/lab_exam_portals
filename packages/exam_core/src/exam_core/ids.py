"""Identifier types shared by every part of the system.

Lab IDs end up in file paths, certificate subjects and package bindings, so they are
validated with an allowlist the moment they enter the system.
"""

from typing import Annotated

from pydantic import StringConstraints, TypeAdapter

LAB_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$"

LabId = Annotated[str, StringConstraints(pattern=LAB_ID_PATTERN)]

_lab_id_adapter: TypeAdapter[str] = TypeAdapter(LabId)


def validate_lab_id(value: str) -> str:
    """Return `value` if it is a valid lab ID, otherwise raise `pydantic.ValidationError`."""
    return _lab_id_adapter.validate_python(value)
