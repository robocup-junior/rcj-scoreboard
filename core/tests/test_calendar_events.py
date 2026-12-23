"""One calendar event model: scope, venue kinds, who may edit what, the old blocks page (#388, #435)."""

import datetime
import zoneinfo

import pytest
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent
from core.team_events.display import calendar_events, events_for_team, scope_q
from core.team_events.service import (
    audience_team_ids,
    audiences,
    event_league_ids,
    scope_league_ids,
)
from core.tests.factories import LeagueFactory, TeamFactory
from tests.helpers import as_add_events, as_edit_event, legacy_audience

pytestmark = pytest.mark.django_db

T = datetime.time


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def stamp(tournament, hour, minute=0):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return datetime.datetime.combine(tournament.start_date, datetime.time(hour, minute), tzinfo=tz)


def make(tournament, *, teams=(), leagues=(), disciplines="", **fields):
    defaults = {
        "name": "Briefing",
        "kind": "briefing",
        "starts_at": stamp(tournament, 10),
        "ends_at": stamp(tournament, 10, 15),
        "published_at": timezone.now(),
    }
    event = TeamEvent.objects.create(
        tournament=tournament, disciplines=disciplines, **{**defaults, **fields}
    )
    event.teams.set(teams)
    event.leagues.set(leagues)
    return event


def payload(tournament, **extra):
    return legacy_audience(
        {
            "name": "Briefing",
            "kind": "briefing",
            "starts_at": f"{tournament.start_date.isoformat()}T10:00",
            "ends_at": f"{tournament.start_date.isoformat()}T10:15",
            "field": "",
            "staff": "",
            "status": "scheduled",
            "grid_after": "",
            **extra,
        }
    )


@pytest.fixture
def soccer_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SOC")


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")


@pytest.fixture
def world(tournament, soccer_league, rescue_league):
    """Two soccer teams, one rescue team."""
    return {
        "soccer_a": TeamFactory(league=soccer_league, name="SA"),
        "soccer_b": TeamFactory(league=soccer_league, name="SB"),
        "rescue_a": TeamFactory(league=rescue_league, name="RA"),
    }


def _at(tournament, hm):
    return f"{tournament.start_date.isoformat()}T{hm}" if hm else ""


def _reset():
    TeamEvent.objects.all().delete()


def test_the_edit_form_saves_or_refuses_the_grid_restart(host_client, tournament):
    cases = [
        # (scheduling, grid_after, custom, saved or the refusal)
        ("avoid", "restart", None, ("avoid", "restart", None)),
        # A restart time only goes with a custom restart: with "keep" it is dropped.
        ("avoid", "keep", "10:45", ("avoid", "keep", None)),
        # Only an Avoid has a grid restart: any other label clears it.
        ("try", "keep", None, ("try", "", None)),
        ("", "restart", None, ("", "", None)),
        ("avoid", "", None, "Choose where the grid continues after this block."),
        ("avoid", "custom", None, "Enter the time the grid restarts."),
        ("avoid", "custom", "10:05", "The grid cannot restart before the block ends."),
        ("bogus", "restart", None, "Select a valid choice."),
    ]
    for scheduling, grid_after, custom, saved in cases:
        event = make(
            tournament, name="Photo", kind="blocked", grid_after="restart", published_at=None
        )
        response = host_client.post(
            url("team_event_edit", tournament, pk=event.pk),
            as_edit_event(
                {
                    "name": "Photo",
                    "kind": "blocked",
                    "starts_at": _at(tournament, "10:00"),
                    "ends_at": _at(tournament, "10:15"),
                    "scheduling": scheduling,
                    "grid_after": grid_after,
                    "custom_start": _at(tournament, custom),
                    "audience": ["everyone"],
                    "public_present": "1",
                }
            ),
        )
        event.refresh_from_db()
        case = (scheduling, grid_after, custom)
        if isinstance(saved, str):
            assert response.status_code == 400 and saved in response.content.decode(), case
            assert (event.scheduling, event.grid_after) == ("avoid", "restart"), case  # unchanged
        else:
            assert response.status_code == 302, case
            assert (event.scheduling, event.grid_after, event.custom_start) == saved, case
        event.delete()


def test_the_add_form_takes_scope_label_and_grid_fields(
    host_client, tournament, soccer_league, rescue_league, world
):
    create = url("team_event_create", tournament)

    def add(**fields):
        body = {
            "name": "Item",
            "kind": "briefing",
            "starts_at": _at(tournament, "10:00"),
            "ends_at": _at(tournament, "10:15"),
            **fields,
        }
        return host_client.post(create, as_add_events(body))

    # Each kind of scope is saved as chosen; a host is never asked to confirm leagues.
    cases = [
        ({}, "", set(), set()),
        ({"disciplines": ["soccer", "rescue"]}, "rescue,soccer", set(), set()),
        ({"leagues": [soccer_league.pk]}, "", {soccer_league.pk}, set()),
        ({"leagues": [rescue_league.pk]}, "", {rescue_league.pk}, set()),
        ({"teams": [world["rescue_a"].pk]}, "", set(), {world["rescue_a"].pk}),
        (
            {"teams": [world["soccer_a"].pk, world["soccer_b"].pk]},
            "",
            set(),
            {world["soccer_a"].pk, world["soccer_b"].pk},
        ),
    ]
    for index, (extra, disciplines, leagues, teams) in enumerate(cases):
        when = {
            "starts_at": f"{tournament.start_date.isoformat()}T{9 + index:02d}:00",
            "ends_at": f"{tournament.start_date.isoformat()}T{9 + index:02d}:15",
        }
        response = host_client.post(
            create, as_add_events(payload(tournament, name=f"E{index}", **when, **extra))
        )
        assert response.status_code == 302, response.content.decode()[:500]
        saved = TeamEvent.objects.get(name=f"E{index}")
        assert saved.disciplines == disciplines
        assert {lg.pk for lg in saved.leagues.all()} == leagues
        assert {t.pk for t in saved.teams.all()} == teams
    _reset()

    # The audience takes only the tournament's disciplines.
    response = add(audience=["d:chess"])
    assert response.status_code == 400
    assert "Choose groups and people of this tournament." in response.content.decode()
    assert not TeamEvent.objects.exists()
    assert add(audience=["d:soccer"]).status_code == 302
    _reset()

    # A venue kind cannot be scoped to single teams.
    response = host_client.post(
        create, as_add_events(payload(tournament, kind="lunch", teams=[world["soccer_a"].pk]))
    )
    assert response.status_code == 400 and b"not to single teams" in response.content

    # A new item takes its category's scheduling unless one is chosen.
    for kind, scheduling, saved in [
        ("blocked", None, ("avoid", "restart")),  # the category's own label
        ("briefing", None, ("", "")),
        ("blocked", "try", ("try", "")),  # a label chosen on the form wins
        ("lunch", "avoid", ("avoid", "restart")),  # any category can be an Avoid
    ]:
        assert (
            add(kind=kind, **({} if scheduling is None else {"scheduling": scheduling})).status_code
            == 302
        )
        event = TeamEvent.objects.get(name="Item")
        assert (event.scheduling, event.grid_after) == saved, (kind, scheduling)
        event.delete()

    # Info only, the blocked grid fields, and a custom restart set on the event's own form.
    assert add(name="Note", scheduling="info").status_code == 302
    assert TeamEvent.objects.get(name="Note").is_info
    response = host_client.post(
        create,
        as_add_events(payload(tournament, name="Photo", kind="blocked", grid_after="restart")),
    )
    assert response.status_code == 302
    saved = TeamEvent.objects.get(name="Photo")
    assert saved.grid_after == "restart" and saved.is_avoid
    edit = url("team_event_edit", tournament, pk=saved.pk)
    blocked = payload(
        tournament,
        name="Photo",
        kind="blocked",
        scheduling="avoid",
        grid_after="custom",
        custom_start=_at(tournament, "10:30"),
    )
    assert host_client.post(edit, as_edit_event(blocked)).status_code == 302
    saved.refresh_from_db()
    assert saved.grid_after == "custom" and saved.custom_start.minute == 30
    early = {**blocked, "custom_start": _at(tournament, "10:05")}
    assert host_client.post(edit, as_edit_event(early)).status_code == 400
    note = host_client.post(
        create,
        as_add_events(
            payload(tournament, name="N", kind="lunch", grid_after="keep", confirm_overlaps="1")
        ),
    )
    assert note.status_code == 302  # inside the Photo Avoid period: confirmed
    assert TeamEvent.objects.get(name="N").grid_after == ""
    _reset()

    # Lunches clash only when they share a league.
    a, b, c = (LeagueFactory(tournament=tournament, abbrev=x) for x in ("LA", "LB", "LC"))

    def lunch(**extra):
        return host_client.post(
            create, as_add_events(payload(tournament, kind="lunch", name="Lunch", **extra))
        ).status_code

    assert lunch(leagues=[a.pk, b.pk]) == 302
    assert lunch(leagues=[c.pk]) == 302
    assert lunch(leagues=[b.pk]) == 400
    assert lunch() == 302  # every league may sit beside league lunches ...
    assert lunch() == 400  # ... but not beside another global one


# --- the scope ---------------------------------------------------------------------------


def test_the_scope_reaches_the_right_teams_leagues_and_calendars(
    tournament, soccer_league, rescue_league, world, django_assert_max_num_queries
):
    everyone = {t.pk for t in world.values()}
    assert audience_team_ids(make(tournament)) == everyone
    assert make(tournament).is_competition_wide
    assert audience_team_ids(make(tournament, disciplines="rescue")) == {world["rescue_a"].pk}
    assert audience_team_ids(make(tournament, disciplines="soccer,rescue")) == everyone
    league_event = make(tournament, leagues=[soccer_league])
    assert audience_team_ids(league_event) == {world["soccer_a"].pk, world["soccer_b"].pk}
    assert not league_event.is_competition_wide
    team_event = make(tournament, teams=[world["soccer_a"]])
    assert audience_team_ids(team_event) == {world["soccer_a"].pk}
    group = make(tournament, teams=[world["soccer_a"], world["rescue_a"]])
    assert audience_team_ids(group) == {world["soccer_a"].pk, world["rescue_a"].pk}
    # A discipline plus a single team of another discipline, as a union.
    mixed = make(tournament, disciplines="rescue", teams=[world["soccer_b"]])
    assert audience_team_ids(mixed) == {world["rescue_a"].pk, world["soccer_b"].pk}

    # A late team joins a league event, and audiences batch their queries.
    with django_assert_max_num_queries(6):
        found = audiences(TeamEvent.objects.prefetch_related("teams", "leagues"))
    late = TeamFactory(league=soccer_league)
    assert late.pk not in found[league_event.pk]
    assert late.pk in audience_team_ids(league_event)
    _reset()

    # League ids follow the scope.
    assert event_league_ids(make(tournament)) == {soccer_league.pk, rescue_league.pk}
    assert event_league_ids(make(tournament, disciplines="rescue")) == {rescue_league.pk}
    assert event_league_ids(make(tournament, teams=[world["rescue_a"]])) == {rescue_league.pk}
    leagues = [soccer_league, rescue_league]
    assert scope_league_ids(make(tournament), leagues) is None
    assert scope_league_ids(make(tournament, disciplines="soccer"), leagues) == {soccer_league.pk}
    _reset()

    # What a calendar or a team sees: its own events and those of every higher scope.
    make(tournament, name="whole")
    make(tournament, name="soccer", disciplines="soccer")
    make(tournament, name="rescue", disciplines="rescue")
    make(tournament, name="league", leagues=[soccer_league])
    make(tournament, name="team", teams=[world["soccer_a"]])
    make(tournament, name="other", teams=[world["soccer_b"]])

    def names(qs):
        return {e.name for e in qs}

    all_names = {"whole", "soccer", "rescue", "league", "team", "other"}
    assert names(calendar_events(tournament)) == all_names
    assert names(calendar_events(tournament, league=soccer_league)) == all_names - {"rescue"}
    assert names(calendar_events(tournament, league=rescue_league)) == {"whole", "rescue"}
    assert names(calendar_events(tournament, team=world["soccer_a"])) == {
        "whole",
        "soccer",
        "league",
        "team",
    }
    assert names(calendar_events(tournament, discipline="rescue")) == {"whole", "rescue"}
    window = calendar_events(tournament, start=stamp(tournament, 11), end=stamp(tournament, 12))
    assert not window.exists()
    assert scope_q(team=world["rescue_a"])
    _reset()

    make(tournament, name="whole")
    make(tournament, name="rescue only", disciplines="rescue")
    make(tournament, name="mine", teams=[world["soccer_a"]])
    make(tournament, name="draft", published_at=None)
    make(tournament, name="lunch", kind="lunch", published_at=timezone.now())
    assert names(events_for_team(world["soccer_a"], public=False)) == {"whole", "mine"}
    with_venue = names(events_for_team(world["soccer_a"], public=False, include_venue=True))
    assert with_venue == {"whole", "mine", "lunch"}
    assert names(events_for_team(world["rescue_a"], public=False)) == {"whole", "rescue only"}

    # An event cannot name a league of another tournament.
    with pytest.raises(ValueError), transaction.atomic():
        make(tournament).leagues.add(LeagueFactory())


def test_deleting_a_league_or_team_removes_the_events_only_it_scoped(
    tournament, soccer_league, rescue_league, world
):
    from core.models import Team

    only_league = make(tournament, name="only-league", leagues=[rescue_league])
    both = make(tournament, name="both", leagues=[rescue_league, soccer_league])
    only_team = make(tournament, name="only-team", teams=[world["soccer_a"]])
    group = make(tournament, name="group", teams=[world["soccer_a"], world["soccer_b"]])
    make(tournament, name="everyone")
    rescue_league.delete()
    Team.objects.filter(pk=world["soccer_a"].pk).delete()
    left = set(TeamEvent.objects.values_list("name", flat=True))
    # No event widened into "the whole competition" because its only scope went away.
    assert left == {"both", "group", "everyone"}
    assert {only_league.pk, only_team.pk}.isdisjoint(TeamEvent.objects.values_list("pk", flat=True))
    assert {t.pk for t in group.teams.all()} == {world["soccer_b"].pk}
    assert both.pk
    # Deleting every team of a group event removes it instead of widening it.
    soccer_league.delete()  # its teams and the league go in one cascade
    assert set(TeamEvent.objects.values_list("name", flat=True)) == {"everyone"}


# --- who may edit what (C-CAL-1) ---------------------------------------------------------


def test_a_committee_creates_across_leagues_after_a_confirmation_and_not_for_everyone(
    client_for, tournament, soccer_league, rescue_league
):
    create = url("team_event_create", tournament)
    committee = client_for("soccer.committee")
    own = committee.post(
        create, as_add_events(payload(tournament, name="Own", leagues=[soccer_league.pk]))
    )
    assert own.status_code == 302
    foreign = payload(tournament, name="Foreign", leagues=[rescue_league.pk])
    asked = committee.post(create, as_add_events(foreign))
    assert asked.status_code == 400 and b"leagues you do not schedule" in asked.content
    assert b"RES" in asked.content
    assert not TeamEvent.objects.filter(name="Foreign").exists()
    assert (
        committee.post(create, as_add_events({**foreign, "confirm_leagues": "1"})).status_code
        == 302
    )
    assert TeamEvent.objects.filter(name="Foreign").exists()
    # A discipline scope touches that discipline's leagues, so it asks too.
    discipline = payload(tournament, name="Disc", disciplines=["rescue"])
    assert committee.post(create, discipline).status_code == 400
    # The whole competition stays host-only.
    response = committee.post(create, as_add_events(payload(tournament, name="Everyone")))
    assert response.status_code == 400 and b"only organizers" in response.content
    assert not TeamEvent.objects.filter(name="Everyone").exists()
    host = client_for("host").post(create, as_add_events(payload(tournament, name="Everyone")))
    assert host.status_code == 302
    everyone = TeamEvent.objects.get(name="Everyone")
    assert committee.get(url("team_event_edit", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_delete", tournament, pk=everyone.pk)).status_code == 403
