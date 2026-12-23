"""The event calendar page: who opens it, what its data carries per caller, how many queries (#370)."""

import datetime

import pytest
from django.urls import reverse

from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    make_event_block,
)
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

T = datetime.time


def url(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def data(client, tournament):
    return client.get(reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})).json()


@pytest.fixture
def soccer_day(tournament, league, stage):
    """Two matches on day one, on two tables, plus a lunch block."""
    first_field = open_field(tournament, name="Table 1")
    second_field = open_field(tournament, name="Table 2")
    one = scheduled_match(stage, start=at(tournament, 9), field=first_field)
    two = scheduled_match(stage, start=at(tournament, 9, 30), field=second_field)
    make_event_block(
        tournament=tournament,
        name="Lunch break",
        date=tournament.start_date,
        starts_at=T(11),
        ends_at=T(11, 30),
        kind="lunch",
    )
    return one, two


def test_the_calendar_data_of_a_host(host_client, tournament, stage):
    field = open_field(tournament)
    scheduled_match(
        stage,
        start=at(tournament, 10),
        field=field,
        home_team=None,
        away_team=None,
        home_placeholder="Round 3 pairing",
        away_placeholder="",
    )
    (match,) = data(host_client, tournament)["matches"]
    assert (match["home"], match["away"]) == ("Round 3 pairing", "To be decided")

    # A host can move rescue runs, and they open the run page.
    from rescue.tests.factories import RescueFieldFactory, RescueRunFactory

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    rescue_stage = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    arena = RescueFieldFactory(tournament=tournament, name="Arena 1")
    run = RescueRunFactory(stage=rescue_stage, field=arena, start_time=at(tournament, 10), map=None)
    got = data(host_client, tournament)
    (shown,) = [m for m in got["matches"] if m["kind"] == "run"]
    assert (shown["id"], shown["edit"], shown["table"], shown["dur"]) == (
        run.pk,
        True,
        arena.pk,
        10,
    )
    assert shown["url"].endswith(f"/rescue/runs/{run.pk}/")
    assert "Arena 1" in {t["name"] for t in got["tables"]}

    # Soccer and rescue fields carry their field type badge, rooms none.
    FieldFactory(tournament=tournament, name="Field 9", table_type="1v1")
    RescueFieldFactory(tournament=tournament, name="Arena 9", table_type="maze")
    FieldFactory(tournament=tournament, name="Hall", group="room")
    badges = {t["name"]: t["badge"] for t in data(host_client, tournament)["tables"]}
    assert badges["Field 9"] == "Soccer 1v1"
    assert badges["Arena 9"] == "Maze"
    assert badges.get("Hall", "") == ""


# --- who sees what -------------------------------------------------------------------------


def test_the_calendar_data_per_caller(client_for, schedule_viewer_for, tournament, soccer_day):
    from rescue.tests.factories import RescueFieldFactory

    # A rescue committee sees blocks but no soccer matches.
    got = data(client_for("rescue.committee"), tournament)
    assert "Lunch break" in {e["name"] for e in got["events"]}
    assert got["matches"] == [] and got["unplaced"] == []
    assert "Table 1" not in {t["name"] for t in got["tables"]}

    # The match panel data needs the edit capability. A match is scheduled on the calendar
    # itself: no page to open, the panel holds the rest.
    def panel(client):
        return {(m["importance"], m["auto"], m["url"]) for m in data(client, tournament)["matches"]}

    assert panel(client_for("host")) == {("", True, None)}
    assert panel(schedule_viewer_for(tournament)) == {(None, False, None)}

    # A shared location serving no league shows for every committee.
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    FieldFactory(tournament=tournament, name="Main hall", group="other")
    RescueFieldFactory(tournament=tournament, name="Arena 1")
    soccer = {t["name"] for t in data(client_for("soccer.committee"), tournament)["tables"]}
    rescue = {t["name"] for t in data(client_for("rescue.committee"), tournament)["tables"]}
    assert "Main hall" in soccer and "Main hall" in rescue
    assert "Table 1" in soccer and "Table 1" not in rescue
    assert "Arena 1" in rescue and "Arena 1" not in soccer
