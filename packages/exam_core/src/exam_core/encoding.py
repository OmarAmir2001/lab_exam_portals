"""Bytes fields carried as standard base64 text in JSON file formats."""

import base64
from typing import Annotated

from pydantic import BeforeValidator, PlainSerializer


def _decode(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        try:
            return base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValueError("not valid base64") from exc
    raise ValueError("expected base64 text")


B64Bytes = Annotated[
    bytes,
    BeforeValidator(_decode),
    PlainSerializer(lambda b: base64.b64encode(b).decode("ascii"), return_type=str),
]
