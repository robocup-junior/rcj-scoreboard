"""One calendar event model: scope, venue kinds, who may edit what, the old blocks page (#388, #435)."""

import datetime
import zoneinfo

import pytest
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent
from core.team_events import (
    audience_team_ids,
    audiences,
    calendar_events,
    event_league_ids,
    events_for_team,
    scope_league_ids,
    scope_q,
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
        "place": "Hall",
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
            "place": "Hall",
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


# --- the scheduling label and the grid restart, as the forms take them ----------------------


def _at(tournament, hm):
    return f"{tournament.start_date.isoformat()}T{hm}" if hm else ""


@pytest.mark.parametrize(
    "scheduling, grid_after, custom, saved",
    [
        pytest.param("avoid", "restart", None, ("avoid", "restart", None), id="avoid-restart"),
        # A restart time only goes with a custom restart: with "keep" it is dropped.
        pytest.param("avoid", "keep", "10:45", ("avoid", "keep", None), id="keep-drops-time"),
        # Only an Avoid has a grid restart: any other label clears it.
        pytest.param("try", "keep", None, ("try", "", None), id="try-has-no-restart"),
        pytest.param("", "restart", None, ("", "", None), id="normal-has-no-restart"),
        pytest.param(
            "avoid",
            "",
            None,
            "Choose where the grid continues after this block.",
            id="avoid-needs-a-choice",
        ),
        pytest.param(
            "avoid", "custom", None, "Enter the time the grid restarts.", id="custom-needs-a-time"
        ),
        pytest.param(
            "avoid",
            "custom",
            "10:05",
            "The grid cannot restart before the block ends.",
            id="custom-not-inside-the-block",
        ),
        pytest.param("bogus", "restart", None, "Select a valid choice.", id="unknown-label"),
    ],
)
def test_the_edit_form_saves_or_refuses_the_grid_restart(
    host_client, tournament, scheduling, grid_after, custom, saved
):
    event = make(tournament, name="Photo", kind="blocked", grid_after="restart", published_at=None)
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
    if isinstance(saved, str):
        assert response.status_code == 400 and saved in response.content.decode()
        assert (event.scheduling, event.grid_after) == ("avoid", "restart")  # unchanged
    else:
        assert response.status_code == 302
        assert (event.scheduling, event.grid_after, event.custom_start) == saved


@pytest.mark.parametrize(
    "kind, scheduling, saved",
    [
        ("blocked", None, ("avoid", "restart")),  # the category's own label
        ("briefing", None, ("", "")),
        ("blocked", "try", ("try", "")),  # a label chosen on the form wins
        ("lunch", "avoid", ("avoid", "restart")),  # any category can be an Avoid
    ],
)
def test_a_new_item_takes_its_categorys_scheduling_unless_one_is_chosen(
    host_client, tournament, kind, scheduling, saved
):
    extra = {} if scheduling is None else {"scheduling": scheduling}
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events(
            {
                "name": "Item",
                "kind": kind,
                "starts_at": _at(tournament, "10:00"),
                "ends_at": _at(tournament, "10:15"),
                "place": "Hall",
                **extra,
            }
        ),
    )
    assert response.status_code == 302
    event = TeamEvent.objects.get(name="Item")
    assert (event.scheduling, event.grid_after) == saved


@pytest.mark.parametrize("value, ok", [("d:soccer", True), ("d:chess", False)])
def test_the_audience_takes_only_the_tournaments_disciplines(
    host_client, tournament, soccer_league, value, ok
):
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events(
            {
                "name": "Item",
                "kind": "briefing",
                "starts_at": _at(tournament, "10:00"),
                "ends_at": _at(tournament, "10:15"),
                "place": "Hall",
                "audience": [value],
            }
        ),
    )
    assert response.status_code == (302 if ok else 400)
    assert TeamEvent.objects.filter(name="Item").exists() is ok
    if not ok:
        assert "Choose groups and people of this tournament." in response.content.decode()


# --- the scope ---------------------------------------------------------------------------


def test_the_scope_is_any_combination_and_nothing_selected_is_the_whole_competition(
    tournament, soccer_league, rescue_league, world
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


def test_a_late_team_joins_a_league_event_and_audiences_batch_their_queries(
    tournament, soccer_league, world, django_assert_max_num_queries
):
    events = [make(tournament, leagues=[soccer_league]) for _ in range(5)] + [make(tournament)]
    with django_assert_max_num_queries(6):
        found = audiences(TeamEvent.objects.prefetch_related("teams", "leagues"))
    late = TeamFactory(league=soccer_league)
    assert late.pk not in found[events[0].pk]
    assert late.pk in audience_team_ids(events[0]) and late.pk in audience_team_ids(events[-1])


def test_league_ids_follow_the_scope(tournament, soccer_league, rescue_league, world):
    assert event_league_ids(make(tournament)) == {soccer_league.pk, rescue_league.pk}
    assert event_league_ids(make(tournament, disciplines="rescue")) == {rescue_league.pk}
    assert event_league_ids(make(tournament, teams=[world["rescue_a"]])) == {rescue_league.pk}
    leagues = [soccer_league, rescue_league]
    assert scope_league_ids(make(tournament), leagues) is None
    assert scope_league_ids(make(tournament, disciplines="soccer"), leagues) == {soccer_league.pk}


def test_deleting_a_league_or_team_removes_the_events_only_it_scoped(
    tournament, soccer_league, rescue_league, world
):
    only_league = make(tournament, name="only-league", leagues=[rescue_league])
    both = make(tournament, name="both", leagues=[rescue_league, soccer_league])
    only_team = make(tournament, name="only-team", teams=[world["soccer_a"]])
    group = make(tournament, name="group", teams=[world["soccer_a"], world["soccer_b"]])
    everyone = make(tournament, name="everyone")
    rescue_league.delete()
    world["soccer_a"].delete()
    left = set(TeamEvent.objects.values_list("name", flat=True))
    # No event widened into "the whole competition" because its only scope went away.
    assert left == {"both", "group", "everyone"}
    assert {only_league.pk, only_team.pk}.isdisjoint(TeamEvent.objects.values_list("pk", flat=True))
    assert {t.pk for t in group.teams.all()} == {world["soccer_b"].pk}
    assert both.pk and everyone.pk


def test_v3_1_deleting_every_team_of_a_group_event_removes_it_instead_of_widening_it(
    tournament, soccer_league, world
):
    group = make(tournament, name="group", teams=[world["soccer_a"], world["soccer_b"]])
    league_and_team = make(
        tournament, name="league+team", leagues=[soccer_league], teams=[world["soccer_a"]]
    )
    make(tournament, name="everyone")
    soccer_league.delete()  # its teams and the league go in one cascade
    assert set(TeamEvent.objects.values_list("name", flat=True)) == {"everyone"}
    assert group.pk and league_and_team.pk


def test_v3_1_deleting_all_the_teams_of_a_group_event_in_one_query(tournament, world):
    from core.models import Team

    group = make(tournament, name="group", teams=[world["soccer_a"], world["soccer_b"]])
    make(tournament, name="partial", teams=[world["soccer_a"], world["rescue_a"]])
    Team.objects.filter(pk__in=[world["soccer_a"].pk, world["soccer_b"].pk]).delete()
    left = set(TeamEvent.objects.values_list("name", flat=True))
    assert left == {"partial"}
    assert not TeamEvent.objects.filter(pk=group.pk).exists()


def test_an_event_cannot_name_a_league_of_another_tournament(tournament):

    other = LeagueFactory()
    with pytest.raises(ValueError), transaction.atomic():
        make(tournament).leagues.add(other)


# --- the filters the calendar uses -------------------------------------------------------


def test_calendar_events_for_a_league_team_and_discipline(
    tournament, soccer_league, rescue_league, world
):
    whole = make(tournament, name="whole")
    soccer = make(tournament, name="soccer", disciplines="soccer")
    rescue = make(tournament, name="rescue", disciplines="rescue")
    league = make(tournament, name="league", leagues=[soccer_league])
    team = make(tournament, name="team", teams=[world["soccer_a"]])
    other_team = make(tournament, name="other", teams=[world["soccer_b"]])
    names = lambda qs: {e.name for e in qs}  # noqa: E731
    assert names(calendar_events(tournament)) == {
        "whole",
        "soccer",
        "rescue",
        "league",
        "team",
        "other",
    }
    assert names(calendar_events(tournament, league=soccer_league)) == {
        "whole",
        "soccer",
        "league",
        "team",
        "other",
    }
    assert names(calendar_events(tournament, league=rescue_league)) == {"whole", "rescue"}
    # A team sees its own events and those of every higher scope it belongs to (M-C6b).
    assert names(calendar_events(tournament, team=world["soccer_a"])) == {
        "whole",
        "soccer",
        "league",
        "team",
    }
    assert names(calendar_events(tournament, discipline="rescue")) == {"whole", "rescue"}
    assert {whole, soccer, rescue, league, team, other_team}
    window = calendar_events(tournament, start=stamp(tournament, 11), end=stamp(tournament, 12))
    assert not window.exists()
    assert scope_q(team=world["rescue_a"])


def test_events_for_team_follow_the_scope_and_visibility(tournament, soccer_league, world):
    make(tournament, name="whole")
    make(tournament, name="rescue only", disciplines="rescue")
    make(tournament, name="mine", teams=[world["soccer_a"]])
    make(tournament, name="draft", published_at=None)
    make(tournament, name="lunch", kind="lunch", published_at=timezone.now())
    mine = {e.name for e in events_for_team(world["soccer_a"], public=False)}
    assert mine == {"whole", "mine"}
    with_venue = {
        e.name for e in events_for_team(world["soccer_a"], public=False, include_venue=True)
    }
    assert with_venue == {"whole", "mine", "lunch"}
    assert {e.name for e in events_for_team(world["rescue_a"], public=False)} == {
        "whole",
        "rescue only",
    }


# --- the form: scope picker ---------------------------------------------------------------


def test_the_form_has_the_scope_picker_with_pick_lists(host_client, tournament, world):
    html = host_client.get(url("team_event_create", tournament)).content.decode()
    for name in ("audience", "scheduling"):
        assert f'name="{name}"' in html
    assert "data-audience-tree" in html and "data-picklist" in html
    assert 'value="d:soccer"' in html and 'value="everyone"' in html


def test_a_host_saves_each_kind_of_scope(host_client, tournament, soccer_league, world):
    create = url("team_event_create", tournament)
    cases = [
        ({}, "", set(), set()),
        ({"disciplines": ["soccer", "rescue"]}, "rescue,soccer", set(), set()),
        ({"leagues": [soccer_league.pk]}, "", {soccer_league.pk}, set()),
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


def test_info_only_and_the_blocked_grid_fields_are_saved(host_client, tournament):
    create = url("team_event_create", tournament)
    assert (
        host_client.post(
            create, as_add_events(payload(tournament, name="Note", scheduling="info"))
        ).status_code
        == 302
    )
    assert TeamEvent.objects.get(name="Note").is_info
    assert (
        host_client.post(
            create,
            as_add_events(payload(tournament, name="Photo", kind="blocked", grid_after="restart")),
        ).status_code
        == 302
    )
    saved = TeamEvent.objects.get(name="Photo")
    assert saved.grid_after == "restart" and saved.is_avoid
    # A custom restart time is set on the event's own form (the Add events screen has no times).
    edit = url("team_event_edit", tournament, pk=saved.pk)
    blocked = payload(
        tournament,
        name="Photo",
        kind="blocked",
        scheduling="avoid",
        grid_after="custom",
        custom_start=f"{tournament.start_date.isoformat()}T10:30",
    )
    assert host_client.post(edit, as_edit_event(blocked)).status_code == 302
    saved.refresh_from_db()
    assert saved.grid_after == "custom" and saved.custom_start.minute == 30
    early = {**blocked, "custom_start": f"{tournament.start_date.isoformat()}T10:05"}
    assert host_client.post(edit, as_edit_event(early)).status_code == 400
    note = host_client.post(
        create,
        as_add_events(
            payload(tournament, name="N", kind="lunch", grid_after="keep", confirm_overlaps="1")
        ),
    )
    assert note.status_code == 302  # inside the Photo Avoid period: confirmed
    assert TeamEvent.objects.get(name="N").grid_after == ""


def test_a_venue_kind_cannot_be_scoped_to_single_teams(host_client, tournament, world):
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events(payload(tournament, kind="lunch", teams=[world["soccer_a"].pk])),
    )
    assert response.status_code == 400 and b"not to single teams" in response.content


def test_lunches_clash_only_when_they_share_a_league(host_client, tournament):
    a, b, c = (LeagueFactory(tournament=tournament, abbrev=x) for x in ("LA", "LB", "LC"))
    create = url("team_event_create", tournament)
    lunch = {"kind": "lunch", "name": "Lunch"}

    def post(**extra):
        return host_client.post(
            create, as_add_events(payload(tournament, **lunch, **extra))
        ).status_code

    assert post(leagues=[a.pk, b.pk]) == 302
    assert post(leagues=[c.pk]) == 302
    assert post(leagues=[b.pk]) == 400
    assert post() == 302  # every league may sit beside league lunches ...
    assert post() == 400  # ... but not beside another global one


# --- who may edit what (C-CAL-1) ---------------------------------------------------------


def test_a_committee_creates_across_leagues_after_a_confirmation(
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


def test_the_whole_competition_stays_host_only(client_for, tournament, soccer_league):
    create = url("team_event_create", tournament)
    committee = client_for("soccer.committee")
    response = committee.post(create, as_add_events(payload(tournament, name="Everyone")))
    assert response.status_code == 400 and b"only organizers" in response.content
    assert not TeamEvent.objects.exists()
    assert (
        client_for("host")
        .post(create, as_add_events(payload(tournament, name="Everyone")))
        .status_code
        == 302
    )
    everyone = TeamEvent.objects.get()
    edit = url("team_event_edit", tournament, pk=everyone.pk)
    assert committee.get(edit).status_code == 403
    assert committee.post(url("team_event_delete", tournament, pk=everyone.pk)).status_code == 403


def test_a_host_never_gets_the_league_confirmation(host_client, tournament, rescue_league):
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events(payload(tournament, leagues=[rescue_league.pk])),
    )
    assert response.status_code == 302


@pytest.mark.parametrize("role", ["scorer", "viewer", "soccer.scorekeeper"])
def test_result_staff_and_outsiders_cannot_write_events(client_for, tournament, role):
    other = client_for(role)
    assert (
        other.post(
            url("team_event_create", tournament), as_add_events(payload(tournament))
        ).status_code
        == 403
    )


# --- the old Event blocks page ------------------------------------------------------------


def test_the_separate_event_blocks_page_is_gone(host_client, tournament):
    assert host_client.get(f"/t/{tournament.slug}/blocks/").status_code == 404
    # The events page is the calendar's list view now: the old URL redirects there.
    response = host_client.get(url("team_event_list", tournament))
    assert response.status_code == 302 and "view=list" in response["Location"]


def test_the_events_list_shows_scope_and_info_only(host_client, tournament, soccer_league, world):
    make(tournament, name="Opening")
    make(tournament, name="SOC briefing", leagues=[soccer_league], scheduling="info")
    html = host_client.get(url("calendar", tournament) + "?view=list").content.decode()
    assert ">ALL<" in html and ">SOC<" in html and "info only" in html
