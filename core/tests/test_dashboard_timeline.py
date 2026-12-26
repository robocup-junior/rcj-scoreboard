"""Shape 45: the staff dashboard as a timeline (``core.dashboard``)."""

import datetime as dt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.dashboard.context import phase_of
from core.dashboard.schedule import day_view, weeks_view
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from documents.tests.factories import DocumentFactory
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db


def _dates(tournament, first: int, last: int):
    """Move ``tournament`` to run from ``first`` to ``last`` days from its own today."""
    today = timezone.now().astimezone(ZoneInfo(tournament.timezone)).date()
    tournament.start_date = today + dt.timedelta(days=first)
    tournament.end_date = today + dt.timedelta(days=last)
    tournament.save(update_fields=["start_date", "end_date"])
    return today


def _dashboard(client, tournament, **query):
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    response = client.get(url, query)
    assert response.status_code == 200
    return response


@pytest.mark.parametrize(
    "utc_day, expected",
    [
        (7, ("upcoming", "1 day to go")),
        (8, ("live", "Day 1 of 3")),  # already the 9th in Auckland
        (10, ("live", "Day 3 of 3")),
        (11, ("past", "Finished")),
    ],
)
def test_the_phase_follows_the_tournaments_own_calendar(utc_day, expected):
    tournament = SimpleNamespace(
        timezone="Pacific/Auckland",
        start_date=dt.date(2027, 4, 9),
        end_date=dt.date(2027, 4, 11),
    )
    now = dt.datetime(2027, 4, utc_day, 13, 0, tzinfo=dt.UTC)
    assert phase_of(tournament, now) == expected


def test_a_committee_counts_only_its_own_sport_and_empty_rings_are_left_out(
    client_for, host_client, tournament
):
    _dates(tournament, 0, 1)
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="rescue")
    stage = StageFactory(league=soccer)
    now = timezone.now()
    report_match(MatchFactory(stage=stage, scheduled_start=now), 1, 0)
    MatchFactory(stage=stage, scheduled_start=now)
    MatchFactory(stage=stage, scheduled_start=now + dt.timedelta(days=1))  # not today's

    def rings(client):
        found = _dashboard(client, tournament).context["rings"]
        return {ring.label: (ring.done, ring.total) for ring in found}

    # No documents, interviews, inspection or runs: only the matches have something to count.
    assert rings(host_client) == {"Results entered today": (1, 2)}
    assert rings(client_for("soccer.committee")) == {"Results entered today": (1, 2)}
    assert rings(client_for("rescue.committee")) == {}


def test_a_day_that_is_not_the_tournaments_falls_back_to_today(tournament):
    today = _dates(tournament, -1, 1)
    now = timezone.now()
    for requested, shown in [
        ((today + dt.timedelta(days=1)).isoformat(), today + dt.timedelta(days=1)),
        ((today + dt.timedelta(days=9)).isoformat(), today),
        ("nonsense", today),
    ]:
        assert day_view(tournament, requested=requested, now=now)["day"] == shown, requested


def test_empty_weeks_merge_and_passed_deadlines_fold(league):
    tournament = league.tournament
    today = _dates(tournament, 70, 72)
    now = timezone.now()
    DocumentFactory(league=league, name="Poster", default_deadline=now - dt.timedelta(days=1))
    DocumentFactory(league=league, name="TDP", default_deadline=now + dt.timedelta(days=28))

    view = weeks_view(
        tournament, staff=StaffSnapshot(everything=True), leagues=[league], todos=[], now=now
    )

    filled = [week for week in view["weeks"] if week["entries"]]
    assert [week["entries"][0]["text"].split()[0] for week in filled] == ["TDP", "Tournament"]
    # This week, the gap, TDP's week, the gap, the start week: far fewer than eleven rows.
    assert len(view["weeks"]) == 5
    assert view["weeks"][0]["first"] <= today
    assert [entry["text"].split()[0] for entry in view["past"]] == ["Poster"]


def test_podiums_show_shared_places_only_once_the_ranking_is_published(host_client, league):
    tournament = league.tournament
    _dates(tournament, -3, -2)
    stage = StageFactory(league=league)
    match = report_match(MatchFactory(stage=stage), 1, 1)
    for team in (match.home_team, match.away_team):
        StageEntryFactory(stage=stage, team=team)

    assert _dashboard(host_client, tournament).context["podiums"] == []

    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    (podium,) = _dashboard(host_client, tournament).context["podiums"]
    assert [place for place, _team in podium["places"]] == [1, 1]


def test_needs_you_names_three_to_dos_whatever_the_list_below_is_filtered_to(
    host_client, tournament, monkeypatch
):
    import core.views.tournament as views

    _dates(tournament, 30, 31)
    ctx = TodoContext.load(tournament, staff=StaffSnapshot(everything=True))
    items = [
        ctx.item(
            key=f"own{i}",
            league=None,
            stage=None,
            phase=i,
            title=f"To-do {i}",
            hint="",
            url=None,
            cap=None,
            required=i != 0,
            due=timezone.now() + dt.timedelta(days=5 - i),
            done=False,
        )
        for i in range(5)
    ]
    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: {None: items})

    for query in ({}, {"wide": "off"}):
        needs = _dashboard(host_client, tournament, **query).context["needs"]
        # The soonest needed ones; the optional one is not named.
        assert [row.item.key for row in needs["rows"]] == ["own4", "own3", "own2"], query
        assert (needs["needed"], needs["open"]) == (4, 5), query


def test_the_query_count_does_not_grow_with_matches_or_leagues(host_client, tournament):
    _dates(tournament, 0, 1)

    def add_league():
        league = LeagueFactory(tournament=tournament, league_type="soccer")
        TeamFactory(league=league)
        DocumentFactory(league=league)
        stage = StageFactory(league=league)
        MatchFactory(stage=stage, scheduled_start=timezone.now())
        return stage

    def count():
        with CaptureQueriesContext(connection) as queries:
            _dashboard(host_client, tournament)
        return len(queries)

    stage = add_league()
    add_league()
    _dashboard(host_client, tournament)  # first visit: preferences and other once-only rows
    before = count()
    for _ in range(5):
        MatchFactory(stage=stage, scheduled_start=timezone.now())
    add_league()
    assert count() <= before
