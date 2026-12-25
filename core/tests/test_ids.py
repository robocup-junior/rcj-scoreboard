import json

import pytest
from django.http import QueryDict
from django.urls import reverse

from core.forms.calendar import _IdList
from core.ids import parse_pk, parse_pks
from core.notifications.reminders import ReminderError, parse_rows
from core.numbering import natural_name_key
from core.tests.factories import FieldFactory
from core.web.widgets import RankedPicker
from soccer.tests.factories import MatchFactory

#: Text that ``str.isdigit()``, ``int()`` and the ORM each take differently.
NASTY = ["²", "x", "", " 1", "１", "\x00", "9" * 400]  # noqa: RUF001 - a full-width 1


@pytest.mark.sweep
@pytest.mark.parametrize("value", ["²", "٣", "1²", "", None, "-1", "1.5", " ", "9" * 19, "abc"])
def test_parse_pk_refuses_what_int_or_the_orm_would_reject(value):
    assert parse_pk(value) is None


@pytest.mark.sweep
@pytest.mark.parametrize("value, expected", [("7", 7), (" 12 ", 12), ("0", 0), (5, 5)])
def test_parse_pk_reads_plain_ascii_digits(value, expected):
    assert parse_pk(value) == expected


@pytest.mark.parametrize("nasty", NASTY)
def test_the_parsers_of_posted_text_answer_or_refuse_any_text(nasty):
    one = 1 if nasty == " 1" else None
    assert parse_pk(nasty) == one
    assert parse_pks([nasty, 7]) == ([one, 7] if one else [7])
    assert _IdList().valid_value(nasty) == bool(one)
    picked = RankedPicker().value_from_datadict(QueryDict(f"wish_5={nasty}"), {}, "wish")
    assert picked == (["5"] if one else [])
    sorted(["Hall 4", f"Hall 4{nasty}", nasty], key=natural_name_key)
    rows = QueryDict(f"rem__value={nasty}&rem__unit=minutes")
    if one or not nasty:
        assert parse_rows(rows, "rem") == ([1] if one else [])
    else:
        with pytest.raises(ReminderError):
            parse_rows(rows, "rem")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "nasty", [NASTY[0], *(pytest.param(value, marks=pytest.mark.sweep) for value in NASTY[1:])]
)
def test_malformed_text_in_a_request_is_never_a_server_error(host_client, tournament, stage, nasty):
    """Slow because it sends one text to every page that reads an id or a number."""

    def url(name, **kwargs):
        return reverse(name, kwargs={"slug": tournament.slug, **kwargs})

    match = MatchFactory(stage=stage)
    field = FieldFactory(tournament=tournament)
    on_stage = {"abbrev": stage.league.abbrev, "pk": stage.pk}
    start = f"{tournament.start_date.isoformat()}T09:00"
    gets = (
        ("tournament:team_event_publish", {"event": nasty}),
        ("tournament:calendar_marks", {"from": nasty, "to": nasty}),
        ("tournament:calendar_marks", {"id": nasty}),
        ("tournament:calendar_publish_preview", {"items": f"match:{nasty}"}),
        (
            "tournament:team_event_create",
            dict.fromkeys(("length", "instances", "leagues", "tables"), nasty),
        ),
        ("tournament:mail_compose", {"template": nasty}),
        ("tournament:mail_outgoing", {"league": nasty, "team": nasty}),
        ("tournament:mail_outgoing_action", {"do": "send_now", "row": f"mail-{nasty}"}),
        ("tournament:mail_outgoing_action", {"do": "send_now", "row": f"mailing-{nasty}"}),
        ("tournament:setup_reminders", {"level": f"l:teams:{nasty}"}),
        ("tournament:setup_reminders", {"level": f"t:{nasty}"}),
        ("tournament:public_calendar", {"team": nasty}),
        ("soccer:modules", {"q": nasty}),
    )
    posted_json = (
        (
            "tournament:calendar_reminders",
            {"level": {"type": "league", "league": nasty}, "items": [f"event:{nasty}"]},
        ),
        ("tournament:calendar_move", {"match": nasty}),
        (
            "tournament:calendar_move",
            {"match": match.pk, "version": match.version, "start": start, "table": nasty},
        ),
        ("tournament:calendar_move_column", {"target": nasty}),
        (
            "tournament:calendar_move_column",
            {"target": field.pk, "matches": [nasty], "confirm": [nasty], "preview": True},
        ),
        ("tournament:calendar_move_column", {"target": field.pk, "source": nasty}),
        ("tournament:calendar_shift", {"minutes": 5, "matches": [{"id": nasty, "version": 1}]}),
    )
    posted_forms = (("soccer:stage_publish", {"action": "publish", "match_ids": nasty}),)
    host_client.raise_request_exception = False
    sent = [
        *((name, data, host_client.get(url(name), data)) for name, data in gets),
        *(
            (name, data, host_client.post(url(name), json.dumps(data), "application/json"))
            for name, data in posted_json
        ),
        *(
            (name, data, host_client.post(url(name, **on_stage), data))
            for name, data in posted_forms
        ),
    ]
    assert [(name, data) for name, data, response in sent if response.status_code >= 500] == []
