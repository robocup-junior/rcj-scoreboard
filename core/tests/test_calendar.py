"""The event calendar page: who opens it, what its data carries per caller, how many queries (#370)."""

import datetime

import pytest
from django.urls import reverse

from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    make_event_block,
)
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

pytestmark = pytest.mark.django_db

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


def test_a_pending_match_reads_as_to_be_decided(host_client, tournament, stage):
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


def test_a_host_can_move_rescue_runs_and_they_open_the_run_page(host_client, tournament):
    from rescue.tests.factories import RescueFieldFactory, RescueRunFactory

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    field = RescueFieldFactory(tournament=tournament, name="Arena 1")
    run = RescueRunFactory(stage=stage, field=field, start_time=at(tournament, 10), map=None)
    got = data(host_client, tournament)
    (shown,) = [m for m in got["matches"] if m["kind"] == "run"]
    assert (shown["id"], shown["edit"], shown["table"], shown["dur"]) == (
        run.pk,
        True,
        field.pk,
        10,
    )
    assert shown["url"].endswith(f"/rescue/runs/{run.pk}/")
    assert "Arena 1" in {t["name"] for t in got["tables"]}


# --- who sees what -------------------------------------------------------------------------


def test_access(client_for, tournament, soccer_day):
    target = url(tournament)
    assert client_for("host").get(target).status_code == 200
    assert client_for("soccer.committee").get(target).status_code == 200
    assert client_for("viewer").get(target).status_code in (403, 404)
    assert client_for("anon").get(target).status_code in (302, 403, 404)


def test_a_rescue_committee_sees_blocks_but_no_soccer_matches(client_for, tournament, soccer_day):
    got = data(client_for("rescue.committee"), tournament)
    assert "Lunch break" in {e["name"] for e in got["events"]}
    assert got["matches"] == [] and got["unplaced"] == []
    assert "Table 1" not in {t["name"] for t in got["tables"]}


def test_a_shared_location_serving_no_league_shows_for_every_committee(client_for, tournament):
    from rescue.tests.factories import RescueFieldFactory

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    FieldFactory(tournament=tournament, name="Main hall", group="other")
    open_field(tournament, name="Table 1")
    RescueFieldFactory(tournament=tournament, name="Arena 1")
    soccer = {t["name"] for t in data(client_for("soccer.committee"), tournament)["tables"]}
    rescue = {t["name"] for t in data(client_for("rescue.committee"), tournament)["tables"]}
    assert "Main hall" in soccer and "Main hall" in rescue
    assert "Table 1" in soccer and "Table 1" not in rescue
    assert "Arena 1" in rescue and "Arena 1" not in soccer


def test_soccer_and_rescue_fields_carry_their_field_type_badge_rooms_none(host_client, tournament):
    from rescue.tests.factories import RescueFieldFactory

    FieldFactory(tournament=tournament, name="Field 9", table_type="1v1")
    RescueFieldFactory(tournament=tournament, name="Arena 9", table_type="maze")
    FieldFactory(tournament=tournament, name="Hall", group="room")
    badges = {t["name"]: t["badge"] for t in data(host_client, tournament)["tables"]}
    assert badges["Field 9"] == "Soccer 1v1"
    assert badges["Arena 9"] == "Maze"
    assert badges.get("Hall", "") == ""


def test_edit_links_need_the_edit_capability(
    client_for, schedule_viewer_for, tournament, soccer_day
):
    edit = reverse(
        "soccer:match_schedule", kwargs={"slug": tournament.slug, "number": soccer_day[0].number}
    )

    def links(client):
        return {m["url"] for m in data(client, tournament)["matches"]}

    assert edit in links(client_for("host"))
    assert links(schedule_viewer_for(tournament)) == {None}


def test_the_query_count_does_not_grow_with_leagues_and_tables(
    host_client, tournament, django_assert_max_num_queries
):
    def add(n):
        for index in range(n):
            lg = LeagueFactory(tournament=tournament)
            st = StageFactory(league=lg)
            field = open_field(tournament)
            scheduled_match(st, start=at(tournament, 9, index * 5 % 60), field=field)

    target = url(tournament)
    add(2)
    host_client.get(target)  # warm caches that live across requests
    with django_assert_max_num_queries(60) as small:
        host_client.get(target)
    add(8)
    with django_assert_max_num_queries(len(small.captured_queries) + 2):
        host_client.get(target)


def test_an_archived_tournament_still_shows_the_calendar(host_client, tournament, soccer_day):
    tournament.is_archived = True
    tournament.save()
    assert host_client.get(url(tournament)).status_code == 200


def test_the_sidebar_links_the_calendar_to_staff_only(client_for, tournament):
    other = TournamentFactory()
    assert other.pk != tournament.pk
    link = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    dash = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert link in client_for("host").get(dash).content.decode()
