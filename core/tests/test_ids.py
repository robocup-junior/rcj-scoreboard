import json

import pytest
from django.urls import reverse

from core.ids import parse_pk


@pytest.mark.sweep
@pytest.mark.parametrize("value", ["²", "٣", "1²", "", None, "-1", "1.5", " ", "9" * 19, "abc"])
def test_parse_pk_refuses_what_int_or_the_orm_would_reject(value):
    assert parse_pk(value) is None


@pytest.mark.sweep
@pytest.mark.parametrize("value, expected", [("7", 7), (" 12 ", 12), ("0", 0), (5, 5)])
def test_parse_pk_reads_plain_ascii_digits(value, expected):
    assert parse_pk(value) == expected


@pytest.mark.django_db
def test_a_malformed_id_or_number_in_a_request_is_never_a_server_error(host_client, tournament):
    def url(name):
        return reverse(f"tournament:{name}", args=[tournament.slug])

    host_client.raise_request_exception = False
    for name, query in (
        ("team_event_publish", "league=abc"),
        ("team_event_publish", "event=²"),
        ("calendar_marks", "from=²"),
        ("calendar_publish_preview", "matches=²"),
        ("team_event_create", "length=²&instances=²&leagues=²&tables=²"),
        ("mail_outgoing", "league=²"),
        ("public_calendar", "team=%00"),
    ):
        response = host_client.get(f"{url(name)}?{query}")
        assert response.status_code < 500, (name, query)
    body = {"level": {"type": "league", "league": "abc"}, "items": ["event:1"]}
    response = host_client.post(
        url("calendar_reminders"), json.dumps(body), content_type="application/json"
    )
    assert response.status_code == 400
