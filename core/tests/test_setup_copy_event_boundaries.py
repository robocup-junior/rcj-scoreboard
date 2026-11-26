"""Setup copies must not retain another tournament's audience or published values."""

import datetime as dt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from core import audience, audience_readers
from core.setup.copy_tournament import copy_setup
from core.team_events.display import published_view
from core.team_events.service import venue_events
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def copied():
    source = TournamentFactory(
        start_date=dt.date(2026, 7, 1), end_date=dt.date(2026, 7, 2), timezone="Europe/Bratislava"
    )
    target = TournamentFactory(
        start_date=dt.date(2027, 8, 10), end_date=dt.date(2027, 8, 11), timezone="America/New_York"
    )
    league = LeagueFactory(tournament=source, abbrev="ONE")
    LeagueFactory(tournament=source, abbrev="TWO")
    table = FieldFactory(tournament=source, name="Copied table")
    table.leagues.set([league])
    start = dt.datetime.combine(source.start_date, dt.time(12), ZoneInfo(source.timezone))
    event = save_team_event(
        source,
        {
            "name": "League-only lunch",
            "kind": "lunch",
            "starts_at": start,
            "ends_at": start + dt.timedelta(hours=1),
            "place": "Lunch room",
            "fields": [table],
            "audience": audience.from_values([f"l:teams:{league.pk}"], source),
            "public": True,
        },
        confirm=True,
    )
    publish_events(source, [event])
    event.refresh_from_db()
    copy_setup(source, target)
    copy = target.team_events.get(name=event.name)
    copied_league = target.leagues.get(abbrev=league.abbrev)
    team = TeamFactory(league=copied_league)
    outside = TeamFactory(league=target.leagues.get(abbrev="TWO"))
    return SimpleNamespace(
        source=source,
        target=target,
        event=event,
        copy=copy,
        league=league,
        copied_league=copied_league,
        team=team,
        outside=outside,
        table=table,
    )


def test_copied_canonical_audience_names_only_the_equivalent_target_league(copied):
    scopes = audience_readers.effective(copied.copy)
    assert audience_readers.league_ids_in(scopes, list(copied.target.leagues.all())) == {
        copied.copied_league.pk
    }
    reached = audience.resolve(copied.target, scopes)
    assert reached.teams == {copied.team.pk}
    assert copied.outside.pk not in reached.teams


def test_copied_venue_block_applies_to_the_new_league(copied):
    assert [(row.pk, league_id) for row, league_id in venue_events(copied.target, ["lunch"])] == [
        (copied.copy.pk, copied.copied_league.pk)
    ]


@pytest.mark.parametrize("value", ["dates", "tables", "scope"])
def test_copied_publication_has_no_source_values_without_choosing_its_policy(copied, value):
    event = copied.copy
    if event.is_draft:
        assert event.published_snapshot is None
        return
    # Both safe policies remain possible: a fresh draft, or a completely remapped snapshot.
    assert event.published_snapshot is not None
    (visible,) = published_view([event])
    if value == "dates":
        assert visible.starts_at == event.starts_at and visible.ends_at == event.ends_at
        assert (
            visible.starts_at.astimezone(ZoneInfo(copied.target.timezone)).date()
            == copied.target.start_date
        )
    elif value == "tables":
        assert set(event.published_snapshot.get("tables", ())) <= set(
            copied.target.fields.values_list("pk", flat=True)
        )
        assert copied.table.pk not in visible.field_ids
    else:
        scope = event.published_snapshot.get("scope", {})
        assert set(scope.get("leagues", ())) == {copied.copied_league.pk}
        assert copied.league.pk not in scope.get("leagues", ())


def test_copy_already_shifts_working_dates_and_scope_relations_without_people(copied):
    local = copied.copy.starts_at.astimezone(ZoneInfo(copied.target.timezone))
    assert (local.date(), local.hour) == (copied.target.start_date, 12)
    assert list(copied.copy.leagues.all()) == [copied.copied_league]
    assert not copied.copy.teams.exists()
    assert not copied.target.referees.exists() and not copied.target.volunteers.exists()
    assert copied.event.published_snapshot["scope"]["leagues"] == [copied.league.pk]


def test_copied_event_reserves_the_equivalent_target_field(copied):
    target_field = copied.target.fields.get(name=copied.table.name)
    assert copied.copy.field_ids == frozenset({target_field.pk})
    assert copied.table.pk not in copied.copy.field_ids
