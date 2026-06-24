# core/tests/test_logging_filters.py
import logging

from core.logging_filters import RedactRefereeToken


def test_redacts_token_in_path_message():
    f = RedactRefereeToken()
    rec = logging.LogRecord("x", logging.INFO, "", 0, "GET /r/sel.secret HTTP/1.1", None, None)
    assert f.filter(rec) is True
    assert "sel.secret" not in rec.getMessage()
    assert "/r/[redacted]" in rec.getMessage()


def test_redacts_token_in_args():
    f = RedactRefereeToken()
    rec = logging.LogRecord("x", logging.INFO, "", 0, "%s", ("/r/sel.secret",), None)
    f.filter(rec)
    assert "sel.secret" not in rec.getMessage()
