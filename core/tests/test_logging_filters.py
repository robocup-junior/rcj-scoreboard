import logging

import pytest

from core.logging_filters import RedactPathTokens


def _filtered_message(msg, args):
    record = logging.LogRecord("x", logging.INFO, "", 0, msg, args, None)
    filtered = RedactPathTokens().filter(record)
    assert isinstance(filtered, logging.LogRecord)
    return filtered.getMessage()


@pytest.mark.sweep
@pytest.mark.parametrize(
    "msg, args",
    [
        ("GET /accounts/login/verify/?token=SECRET1&challenge=SECRET2 HTTP/1.1", None),
        ("%s", ("<WSGIRequest: GET '/accounts/login/verify/?challenge=SECRET2&token=SECRET1'>",)),
    ],
)
def test_redacts_login_link_query_values(msg, args):
    message = _filtered_message(msg, args)
    assert "SECRET1" not in message
    assert "SECRET2" not in message
    assert "token=[redacted]" in message
    assert "challenge=[redacted]" in message


@pytest.mark.sweep
@pytest.mark.parametrize(
    "query",
    [
        "%74oken=SECRET1&%63hallenge=SECRET2",
        "%74%6F%6b%65%6E=SECRET1&challenge=SECRET2",
        "to%6Ben=SECRET1&challenge=SECRET2",
        "challenge=SECRET2&%54oken=x&token=SECRET1",
    ],
)
def test_redacts_login_link_values_under_percent_encoded_names(query):
    message = _filtered_message("GET %s HTTP/1.1", (f"/accounts/login/verify/?{query}",))
    assert "SECRET1" not in message
    assert "SECRET2" not in message


@pytest.mark.sweep
def test_keeps_other_query_values_and_names():
    message = _filtered_message("GET /x/?page=2&%73ort=name&tokens=ok HTTP/1.1", None)
    assert message == "GET /x/?page=2&%73ort=name&tokens=ok HTTP/1.1"


@pytest.mark.sweep
def test_request_repr_is_redacted_on_a_copy_not_the_original_record():
    class FakeRequest:
        def __repr__(self):
            return "<WSGIRequest: GET '/r/sel.secret'>"

    request = FakeRequest()
    record = logging.LogRecord("x", logging.WARNING, "", 0, "x", None, None)
    record.request = request
    filtered = RedactPathTokens().filter(record)
    assert filtered.request == "<WSGIRequest: GET '/r/[redacted]'>"
    assert record.request is request


@pytest.mark.parametrize(
    "msg, args, prefix",
    [
        ("Not Found: /ical/ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_abcde.ics", None, "/ical/"),
        ("%s", ("/ical/ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_abcde.ics",), "/ical/"),
        ("%(path)s", ({"path": "/t/x/../ical/TOKEN-SECRET.ics"},), "/ical/"),
        ("GET /r/sel.SECRET HTTP/1.1", None, "/r/"),
    ],
)
def test_redacts_calendar_export_and_referee_tokens(msg, args, prefix):
    message = _filtered_message(msg, args)
    assert "SECRET" not in message and "ABCDEF" not in message
    assert f"{prefix}[redacted]" in message
