import logging

import pytest

from core.logging_filters import RedactPathTokens


def _filtered_message(msg, args):
    record = logging.LogRecord("x", logging.INFO, "", 0, msg, args, None)
    filtered = RedactPathTokens().filter(record)
    assert isinstance(filtered, logging.LogRecord)
    return filtered.getMessage()


@pytest.mark.parametrize(
    "msg, args",
    [
        ("Not Found: /ical/ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_abcde.ics", None),
        ("%s", ("/ical/ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_abcde.ics",)),
        ("%(path)s", ({"path": "/t/x/../ical/TOKEN-SECRET.ics"},)),
    ],
)
def test_redacts_calendar_export_token(msg, args):
    message = _filtered_message(msg, args)
    assert "SECRET" not in message and "ABCDEF" not in message
    assert "/ical/[redacted]" in message
