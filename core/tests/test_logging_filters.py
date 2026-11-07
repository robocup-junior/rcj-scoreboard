import io
import logging

import pytest
from django.conf import settings
from pythonjsonlogger.json import JsonFormatter

from core.logging_filters import RedactPathTokens


def _filtered_message(msg, args):
    record = logging.LogRecord("x", logging.INFO, "", 0, msg, args, None)
    filtered = RedactPathTokens().filter(record)
    assert isinstance(filtered, logging.LogRecord)
    return filtered.getMessage()


@pytest.mark.parametrize(
    "msg, args",
    [
        ("GET /r/sel.secret HTTP/1.1", None),
        ("%s", ("/r/sel.secret",)),
        ("%(path)s", ({"path": "/r/sel.secret"},)),
    ],
)
def test_redacts_referee_token(msg, args):
    message = _filtered_message(msg, args)
    assert "sel.secret" not in message
    assert "/r/[redacted]" in message


@pytest.mark.parametrize(
    "msg, args",
    [
        ("GET /rescue/team/7/tok-SECRET/ HTTP/1.1", None),
        ("%s: %s", ("Forbidden", "/rescue/team/7/tok-SECRET/document/upload-image/")),
        ("%(path)s", ({"path": "/prefix/rescue/team/7/tok-SECRET/survey/3/"},)),
        ("%s", ("/rescue/team/7/tok-SECRET",)),
        ("GET /t/cup/team/7/tok-SECRET/documents/3/ HTTP/1.1", None),
        ("%s", ("/t/cup/team/7/tok-SECRET",)),
    ],
)
def test_redacts_team_portal_token_and_keeps_the_rest_of_the_path(msg, args):
    message = _filtered_message(msg, args)
    assert "tok-SECRET" not in message
    assert "/team/7/[redacted]" in message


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


def test_keeps_other_query_values_and_names():
    message = _filtered_message("GET /x/?page=2&%73ort=name&tokens=ok HTTP/1.1", None)
    assert message == "GET /x/?page=2&%73ort=name&tokens=ok HTTP/1.1"


def test_leaves_non_token_paths_alone():
    message = _filtered_message("%s", ("/rescue/cabinet/team/7/",))
    assert message == "/rescue/cabinet/team/7/"


def test_request_repr_is_redacted_on_a_copy_not_the_original_record():
    class FakeRequest:
        def __repr__(self):
            return "<WSGIRequest: GET '/rescue/team/7/tok-SECRET/'>"

    request = FakeRequest()
    record = logging.LogRecord("x", logging.WARNING, "", 0, "x", None, None)
    record.request = request
    filtered = RedactPathTokens().filter(record)
    assert filtered.request == "<WSGIRequest: GET '/rescue/team/7/[redacted]/'>"
    assert record.request is request


@pytest.mark.django_db
def test_portal_4xx_through_django_request_logs_no_token(client):
    """A real 404 on a portal URL, formatted like production (JSON, with
    the `request` extra), never writes the token."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(settings.LOGGING["formatters"]["json"]["format"]))
    handler.addFilter(RedactPathTokens())
    logger = logging.getLogger("django.request")
    logger.addHandler(handler)
    try:
        response = client.get("/t/cup/team/999999/tok-SECRET/document/")
    finally:
        logger.removeHandler(handler)

    assert response.status_code == 404
    output = stream.getvalue()
    assert "Not Found: /t/cup/team/999999/[redacted]/document/" in output
    assert "<WSGIRequest: GET '/t/cup/team/999999/[redacted]/document/'>" in output
    assert "tok-SECRET" not in output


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
