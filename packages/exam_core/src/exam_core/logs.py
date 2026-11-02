"""Log output for every Momtahan service: readable text for a terminal, or one JSON object per
line for a log collector (Loki via Alloy, see docs/MONITORING.md).

A JSON line carries the time (UTC), level, logger, message, any `extra=` fields and the
traceback. Never pass secrets, passwords, wave codes or student answers as log fields: the
collector keeps what it is given.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

# attributes every LogRecord has; anything else on a record came from `extra=` (uvicorn's
# color_message repeats msg with terminal colour codes)
_STANDARD = set(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",
}


class LogFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "service": self.service,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD and key not in line:
                line[key] = value
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def configure_logging(fmt: LogFormat, service: str, level: int = logging.INFO) -> None:
    """Send every logger (ours, uvicorn's, SQLAlchemy's) to stderr in one format. Run uvicorn
    with `log_config=None` so it keeps these handlers instead of installing its own."""
    handler = logging.StreamHandler(sys.stderr)
    if fmt is LogFormat.JSON:
        handler.setFormatter(JsonFormatter(service))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
