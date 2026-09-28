import logging

import pytest

from core.logging_filters import RedactRefereeToken


@pytest.mark.parametrize(
    "msg, args",
    [
        ("GET /r/sel.secret HTTP/1.1", None),
        ("%s", ("/r/sel.secret",)),
        ("%(path)s", ({"path": "/r/sel.secret"},)),
    ],
)
def test_redacts_referee_token(msg, args):
    record = logging.LogRecord("x", logging.INFO, "", 0, msg, args, None)
    assert RedactRefereeToken().filter(record) is True
    assert "sel.secret" not in record.getMessage()
    assert "/r/[redacted]" in record.getMessage()
