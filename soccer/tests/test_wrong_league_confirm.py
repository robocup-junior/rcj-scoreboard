"""A confirmed match on a table that does not serve its league (SSC-034): a later time-only
change on that table does not ask again; moving it onto such a table still does."""

import pytest

from core.tests.factories import LeagueFactory
from soccer.tests.calendar_moves_helpers import marks, minutes, move_payload
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.scheduling_helpers import at, open_field
from tests.facets import scenario
from tests.helpers import post_json, url

pytestmark = pytest.mark.django_db


def _foreign_table(w, name, league):
    table = open_field(w.t, name=name)
    table.leagues.set([league])
    return table


@pytest.fixture
def confirmed(host_client, w):
    """``w.m`` confirmed onto Table 9, which serves only OTH, at 11:05."""
    other = LeagueFactory(tournament=w.t, abbrev="OTH", league_type="soccer")
    table = _foreign_table(w, "Table 9", other)
    move = url("calendar_move", w.t)
    payload = move_payload(w, w.m, "11:05", table)
    asked = post_json(host_client, move, payload, tokens=True)
    assert asked.status_code == 409 and asked.json()["strong"]
    payload["confirm"] = {"kinds": asked.json()["kinds"], "accepted": asked.json()["accepted"]}
    assert post_json(host_client, move, payload, tokens=True).status_code == 200
    w.m.refresh_from_db()
    assert w.m.field_id == table.pk
    return table, other


def facet_a_time_only_drag_on_the_confirmed_table_does_not_ask_again(host_client, w, confirmed):
    table, _other = confirmed
    response = post_json(
        host_client, url("calendar_move", w.t), move_payload(w, w.m, "11:30", table), tokens=True
    )
    assert response.status_code == 200, response.json()
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 11, 30) and w.m.field_id == table.pk


def facet_the_confirmed_table_shows_no_red_marks_for_its_own_match(host_client, w, confirmed):
    table, _other = confirmed
    _data, found = marks(host_client, w, w.m)
    reasons = " ".join(" ".join(found[key]["reasons"]) for key in found if key[0] == table.pk)
    assert "not set up for" not in reasons
    assert (table.pk, minutes(11, 30)) not in found


def facet_moving_to_another_table_that_does_not_serve_the_league_still_asks(
    host_client, w, confirmed
):
    _table, other = confirmed
    second = _foreign_table(w, "Table 8", other)
    response = post_json(
        host_client, url("calendar_move", w.t), move_payload(w, w.m, "11:30", second), tokens=True
    )
    body = response.json()
    assert response.status_code == 409 and body["strong"]
    assert any("Table 8 is not set up for" in line for line in body["warnings"])
    w.m.refresh_from_db()
    assert w.m.field_id != second.pk


test_wrong_league_confirm = scenario("confirmed")
