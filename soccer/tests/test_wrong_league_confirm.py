"""A confirmed match on a table that does not serve its league (SSC-034): a later time-only
change on that table does not ask again; moving it onto such a table still does."""

import pytest

from core.tests.factories import LeagueFactory
from soccer.tests.calendar_moves_helpers import (
    Group,
    api,
    marks,
    minutes,
    move_payload,
    post,
    run_variants,
)
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.scheduling_helpers import at, open_field

pytestmark = pytest.mark.django_db


def _foreign_table(w, name, league):
    table = open_field(w.t, name=name)
    table.leagues.set([league])
    return table


def confirmed(host_client, w):
    """``w.m`` confirmed onto Table 9, which serves only OTH, at 11:05."""
    other = LeagueFactory(tournament=w.t, abbrev="OTH", league_type="soccer")
    table = _foreign_table(w, "Table 9", other)
    move = api("calendar_move", w.t)
    payload = move_payload(w, w.m, "11:05", table)
    asked = post(host_client, move, payload)
    assert asked.status_code == 409 and asked.json()["strong"]
    payload["confirm"] = {"kinds": asked.json()["kinds"], "accepted": asked.json()["accepted"]}
    assert post(host_client, move, payload).status_code == 200
    w.m.refresh_from_db()
    assert w.m.field_id == table.pk
    return table, other


def _a_time_only_drag_on_the_confirmed_table_does_not_ask_again(host_client, w, confirmed):
    table, _other = confirmed
    response = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:30", table))
    assert response.status_code == 200, response.json()
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 11, 30) and w.m.field_id == table.pk


def _the_confirmed_table_shows_no_red_marks_for_its_own_match(host_client, w, confirmed):
    table, _other = confirmed
    _data, found = marks(host_client, w, w.m)
    reasons = " ".join(" ".join(found[key]["reasons"]) for key in found if key[0] == table.pk)
    assert "not set up for" not in reasons
    assert (table.pk, minutes(11, 30)) not in found


def _moving_to_another_table_that_does_not_serve_the_league_still_asks(host_client, w, confirmed):
    _table, other = confirmed
    second = _foreign_table(w, "Table 8", other)
    response = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:30", second))
    body = response.json()
    assert response.status_code == 409 and body["strong"]
    assert any("Table 8 is not set up for" in line for line in body["warnings"])
    w.m.refresh_from_db()
    assert w.m.field_id != second.pk


def test_wrong_league_confirm(host_client, w, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            Group(
                "confirmed",
                [
                    _a_time_only_drag_on_the_confirmed_table_does_not_ask_again,
                    _the_confirmed_table_shows_no_red_marks_for_its_own_match,
                    _moving_to_another_table_that_does_not_serve_the_league_still_asks,
                ],
            ),
        ],
        host_client=host_client,
        host=host,
        w=w,
        lazy={"confirmed": confirmed},
    )
