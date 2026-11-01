"""Log lines for a collector: one JSON object each, with the fields a query needs."""

import json
import logging

from exam_core.logs import JsonFormatter


def test_a_json_line_has_time_level_message_and_extra_fields() -> None:
    record = logging.makeLogRecord(
        {"name": "master.sync", "levelname": "WARNING", "msg": "sync %s", "args": ("failed",)}
    )
    record.lab = "lab-101"
    line = json.loads(JsonFormatter("lab-master:lab-101").format(record))
    assert line["msg"] == "sync failed" and line["level"] == "warning"
    assert line["service"] == "lab-master:lab-101" and line["lab"] == "lab-101"
    assert line["ts"].endswith("+00:00")


def test_a_traceback_stays_inside_the_one_line() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, None)
        import sys

        record.exc_info = sys.exc_info()
    text = JsonFormatter("t").format(record)
    assert "\n" not in text and "ValueError: boom" in json.loads(text)["exc"]
