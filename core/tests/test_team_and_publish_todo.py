"""The to-dos every tournament has about its teams, publishing and backups
(``core.setup.team_and_publish_todo``)."""

import datetime as dt

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.audience import empty
from core.models import (
    ReminderRule,
    StageEntry,
    StageRound,
    TeamContact,
    TeamEvent,
    TodoDismissal,
    User,
)
from core.scopes import StaffSnapshot, staff_snapshot
from core.setup import team_and_publish_todo
from core.setup.todo import TodoContext, tournament_todo
from core.team_events.writes import publish_events
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)
STEPS = {
    "teams",
    "team_no_contact",
    "team_no_match",
    "still_private",
    "items_unpublished",
    "no_go_live",
}


def _open(tournament, *, now=None, staff=HOST, user=None):
    """``{step: [open items]}`` of these to-dos."""
    grouped = tournament_todo(tournament, staff=staff, user=user, now=now)
    out = {}
    for items in grouped.values():
        for item in items:
            if item.step in STEPS and item.state == "open" and not item.hidden:
                out.setdefault(item.step, []).append(item)
    return out


def _days_before(tournament, days):
    ctx = TodoContext.load(tournament, staff=HOST, leagues=[])
    return ctx.event_start - dt.timedelta(days=days)


def _off(tournament, step, **where):
    ReminderRule.objects.create(
        tournament=tournament, category=f"todo.{step}", reminders=[], **where
    )


def _contact(team):
    return TeamContact.objects.create(team=team, email=f"mentor{team.pk}@example.test")


@pytest.mark.parametrize("sport", ["soccer", "rescue", "onstage"])
def test_every_league_asks_for_its_teams_and_their_contacts(tournament, sport):
    league = LeagueFactory(tournament=tournament, league_type=sport)
    now = _days_before(tournament, 40)
    [item] = _open(tournament, now=now)["teams"]
    assert (item.key, item.league) == (f"league:{league.pk}:teams", league)

    first, second, gone = (TeamFactory(league=league, name=n) for n in ("Ants", "Bees", "Cats"))
    stage = StageFactory(league=league, league_app=sport)
    StageEntryFactory(stage=stage, team=gone, status=StageEntry.Status.WITHDRAWN)
    found = _open(tournament, now=now)
    assert "teams" not in found
    [item] = found["team_no_contact"]
    assert item.title.startswith("2 teams") and "Ants, Bees" in item.hint

    # A dismissal holds for these teams; another team without a contact brings it back.
    for key in item.covers:
        TodoDismissal.objects.create(tournament=tournament, key=key)
    assert "team_no_contact" not in _open(tournament, now=now)
    _contact(first)
    assert "team_no_contact" not in _open(tournament, now=now)
    late = TeamFactory(league=league, name="Dogs")
    assert _open(tournament, now=now)["team_no_contact"]
    _contact(late)
    _contact(second)
    assert "team_no_contact" not in _open(tournament, now=now)


def test_a_late_soccer_team_without_a_match(tournament, league):
    stage = StageFactory(league=league)
    teams = [TeamFactory(league=league) for _ in range(2)]
    late = TeamFactory(league=league, name="Late")
    assert "team_no_match" not in _open(tournament)  # nothing is planned yet
    planned = MatchFactory(stage=stage, home_team=None, away_team=None)
    assert "team_no_match" not in _open(tournament)  # a plan without teams
    MatchFactory(stage=stage, home_team=teams[0], away_team=teams[1])
    [item] = _open(tournament)["team_no_match"]
    assert item.title == "Late has no match" and item.stage == stage

    planned.home_team = late
    planned.save()
    assert "team_no_match" not in _open(tournament)
    planned.status = Match.Status.CANCELLED
    planned.save()
    assert "team_no_match" in _open(tournament)

    # In another stage whose matches are not made yet: that stage has a to-do of its own.
    other = StageFactory(league=league)
    entry = StageEntryFactory(stage=other, team=late)
    assert "team_no_match" not in _open(tournament)
    entry.delete()

    # Withdrawn, or in a Swiss stage that still pairs a round: no match to make by hand.
    entry = StageEntryFactory(stage=stage, team=late, status=StageEntry.Status.WITHDRAWN)
    assert "team_no_match" not in _open(tournament)
    entry.status = StageEntry.Status.ACTIVE
    entry.save()
    assert "team_no_match" in _open(tournament)
    stage.stage_type = "swiss"
    stage.save()
    SoccerStageConfigFactory(stage=stage, swiss_rounds=2)
    StageRound.objects.create(stage=stage, index=1, paired_at=timezone.now())
    assert "team_no_match" not in _open(tournament)
    StageRound.objects.create(stage=stage, index=2, paired_at=timezone.now())
    assert "team_no_match" in _open(tournament)


@pytest.mark.parametrize(
    ("step", "default", "fixed"),
    [
        ("still_private", 7, {"is_public": True}),
        ("no_go_live", 14, {"goes_live_on": dt.date(2030, 3, 14)}),
    ],
)
def test_before_the_start_it_asks_to_publish_and_for_the_go_live_date(
    tournament, step, default, fixed
):
    minute = dt.timedelta(minutes=1)
    early = _days_before(tournament, default) - minute
    assert step not in _open(tournament, now=early)
    assert step in _open(tournament, now=early + minute)
    # The tournament's own setting counts, and it can be switched off.
    row = ReminderRule.objects.create(
        tournament=tournament, category=f"todo.{step}", reminders=[{"before": 30 * 24 * 60}]
    )
    assert step in _open(tournament, now=early)
    row.reminders = []
    row.save()
    assert step not in _open(tournament, now=early + minute)
    row.delete()
    for name, value in fixed.items():
        setattr(tournament, name, value)
    tournament.save()
    assert step not in _open(tournament, now=early + minute)


def test_another_tournaments_go_live_date_backs_this_one_up_too(tournament):
    now = _days_before(tournament, 1)
    other = TournamentFactory(
        start_date=tournament.start_date - dt.timedelta(days=9),
        end_date=tournament.end_date - dt.timedelta(days=2),
        goes_live_on=tournament.start_date - dt.timedelta(days=9),
    )
    assert "no_go_live" in _open(tournament, now=now)  # it ends too early
    other.end_date = tournament.end_date
    other.save()
    assert "no_go_live" not in _open(tournament, now=now)


def test_calendar_items_that_start_soon_and_are_not_published(tournament, league, host, client_for):
    now = _days_before(tournament, 0)

    def event(name, hours, *leagues, **extra):
        start = now + dt.timedelta(hours=hours)
        row = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            starts_at=start,
            ends_at=start + dt.timedelta(hours=1),
            **extra,
        )
        row.leagues.set(leagues)
        return row

    def found(user=host):
        staff = staff_snapshot(user, tournament)
        return _open(tournament, now=now, staff=staff, user=user).get("items_unpublished")

    event("Far away", 25)
    event("Over", -1)
    event("Called off", 2, status=TeamEvent.Status.CANCELLED)
    assert found() is None
    opening = event("Opening", 3)
    [item] = found()
    assert item.title == "Publish Opening" and item.due == opening.starts_at
    committee = client_for("soccer.committee")
    member = User.objects.get(pk=committee.session["_auth_user_id"])
    assert found(member) is None  # an item for everyone is the hosts' to publish
    event("Soccer briefing", 2, league)
    assert [i.title for i in found(member)] == ["Publish Soccer briefing"]
    assert "2 calendar items" in found()[0].title

    # Published, then changed; a dismissal is the viewer's own and ends with the next change.
    publish_events(tournament, list(TeamEvent.objects.exclude(name="Called off")))
    assert found() is None
    opening.refresh_from_db()
    opening.name = "Grand opening"
    opening.save()
    [item] = found()
    assert item.title == "Publish the changes of Grand opening"
    TodoDismissal.objects.create(tournament=tournament, key=item.covers[0])
    assert found() is None
    opening.updated_at += dt.timedelta(seconds=5)
    TeamEvent.objects.filter(pk=opening.pk).update(updated_at=opening.updated_at)
    assert found()

    # Called off after it was published: people still see it until that is published, too. An item
    # for named people is on no calendar, so the link does not point at it.
    briefing = TeamEvent.objects.get(name="Soccer briefing")
    briefing.status = TeamEvent.Status.CANCELLED
    briefing.save()
    TodoDismissal.objects.all().delete()
    event("Interview", 1, audience={**empty(), "people": [host.pk]})
    [item] = found()
    assert item.title.startswith("Publish 3 calendar items")
    assert item.url.endswith(f"focus=event%3A{briefing.pk}")

    # Moved to another week: people still expect it today.
    TeamEvent.objects.exclude(pk=opening.pk).delete()
    opening.refresh_from_db()
    publish_events(tournament, [opening])
    assert found() is None
    today = opening.starts_at
    opening.starts_at += dt.timedelta(days=7)
    opening.ends_at += dt.timedelta(days=7)
    opening.save()
    [item] = found()
    assert item.due == today


def test_the_settings_switch_each_of_them_off(tournament, league):
    now = _days_before(tournament, 1)
    other = LeagueFactory(tournament=tournament)
    for lg in (league, other):
        TeamFactory(league=lg)
    LeagueFactory(tournament=tournament, league_type="onstage")
    _off(tournament, "team_no_contact", league=league)
    assert [i.league for i in _open(tournament, now=now)["team_no_contact"]] == [other]
    ReminderRule.objects.all().delete()
    for step in STEPS:
        _off(tournament, step)
    assert _open(tournament, now=now) == {}


def test_nothing_is_asked_after_the_tournament_and_a_committee_gets_no_host_items(
    tournament, league
):
    TeamFactory(league=league)
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    found = _open(tournament, now=_days_before(tournament, 1), staff=committee)
    assert not {"still_private", "no_go_live"} & found.keys()
    end = dt.timedelta(days=(tournament.end_date - tournament.start_date).days + 1)
    assert _open(tournament, now=_days_before(tournament, 0) + end) == {}


def test_more_leagues_and_teams_need_no_more_queries(tournament):
    def fill():
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        home, away, _late = (TeamFactory(league=league) for _ in range(3))
        MatchFactory(stage=stage, home_team=home, away_team=away)

    def queries():
        ctx = TodoContext.load(tournament, staff=HOST)
        ctx.rules  # noqa: B018  (read before, once for every to-do)
        with CaptureQueriesContext(connection) as seen:
            data = team_and_publish_todo.load(ctx)
            for league in ctx.leagues:
                team_and_publish_todo.league_items(league, ctx)
        assert data.no_match and data.no_contact
        return len(seen)

    fill()
    one = queries()
    fill()
    fill()
    assert queries() == one


def test_an_onstage_league_with_a_to_do_is_in_the_dashboards_league_filter(tournament, host_client):
    league = LeagueFactory(tournament=tournament, league_type="onstage", name="Superteam Stage")
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert f'name="league" value="{league.pk}"' in host_client.get(url).content.decode()
