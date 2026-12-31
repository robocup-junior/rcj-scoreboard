"""Withdrawing a team from the whole tournament (TM-030): a button on the team page, a page
that lists what changes, confirmed by typing the team code; it withdraws the team from every
stage and leaves the open matches to the organizer."""

import datetime
from urllib.parse import urlencode

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, ReminderRule, StageEntry, TeamContact, TeamEvent
from core.notifications import optin as optins
from core.notifications import reminders
from core.teams.withdrawal import consequences
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TeamFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _url(name, team, **kwargs):
    league = team.league
    return reverse(
        f"tournament:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": team.pk, **kwargs},
    )


def _event(tournament, team, name, *, days=1):
    start = timezone.now() + datetime.timedelta(days=days)
    event = TeamEvent.objects.create(
        tournament=tournament,
        name=name,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=15),
        published_at=timezone.now(),
    )
    event.teams.set([team])
    return event


@pytest.fixture
def world(tournament, league, stage):
    """A team active in two stages, advanced out of a third, with an open and a cancelled
    match, an upcoming and a past calendar item, and two contacts."""
    team = TeamFactory(league=league, name="Goners")
    later = StageFactory(league=league, name="Finals", order=stage.order + 1)
    earlier = StageFactory(league=league, name="Seeding", order=stage.order + 2)
    active = [StageEntryFactory(stage=stage, team=team), StageEntryFactory(stage=later, team=team)]
    advanced = StageEntryFactory(stage=earlier, team=team, status=StageEntry.Status.ADVANCED)
    open_match = MatchFactory(stage=stage, home_team=team)
    cancelled = MatchFactory(stage=stage, away_team=team)
    cancelled.status = Match.Status.CANCELLED
    cancelled.save()
    upcoming = _event(tournament, team, "Team interview")
    _event(tournament, team, "Yesterday's briefing", days=-1)
    for email in ("a@example.org", "b@example.org"):
        TeamContact.objects.create(team=team, email=email)
    return {
        "team": team,
        "active": active,
        "advanced": advanced,
        "open_match": open_match,
        "cancelled": cancelled,
        "event": upcoming,
    }


def test_the_withdrawal_page_lists_what_changes_and_withdraws_from_every_stage(
    host_client, world, stage, league
):
    team = world["team"]
    body = host_client.get(_url("team_edit", team)).content.decode()
    assert (
        f'<a class="btn btn-outline-warning ms-auto" id="team-withdraw" '
        f'href="{_url("team_withdraw", team)}">Withdraw from tournament</a>' in body
    )
    assert 'type="checkbox" name="withdraw' not in body

    # The confirmation lists what changes and changes nothing.
    response = host_client.get(_url("team_withdraw", team))
    assert response.status_code == 200
    page = response.content.decode()
    assert "Round 1: becomes withdrawn." in page and "Finals: becomes withdrawn." in page
    assert "Seeding: stays advanced." in page
    assert f"#{world['open_match'].number}" in page
    assert f"#{world['cancelled'].number}" not in page
    assert "Forfeit each match" in page and "Reschedule the rounds" in page
    assert "Team interview" in page and "Yesterday&#x27;s briefing" not in page
    assert "Reminders are switched off for this tournament" in page
    assert StageEntry.objects.filter(team=team, status=StageEntry.Status.ACTIVE).count() == 2

    # A wrong team code withdraws nothing.
    response = host_client.post(_url("team_withdraw", team), {"team_code": "goners"})
    assert response.status_code == 200
    assert "Type &#x27;Goners&#x27; exactly to confirm." in response.content.decode()
    assert StageEntry.objects.filter(team=team, status=StageEntry.Status.ACTIVE).count() == 2

    # A next link brings the withdrawal back to that page.
    fixtures = reverse(
        "tournament:entry_list",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )
    page = host_client.get(f"{_url('team_withdraw', team)}?{urlencode({'next': fixtures})}")
    assert f'name="next" value="{fixtures}"' in page.content.decode()

    # Typing the team code withdraws it from every stage and nothing else.
    response = host_client.post(
        _url("team_withdraw", team), {"team_code": " Goners ", "next": fixtures}
    )
    assert response.status_code == 302
    assert response["Location"] == fixtures
    for entry in world["active"]:
        entry.refresh_from_db()
        assert entry.status == StageEntry.Status.WITHDRAWN
        log = LogEntry.objects.get_for_object(entry).order_by("-pk").first()
        assert log.action == LogEntry.Action.UPDATE and "status" in log.changes
    world["advanced"].refresh_from_db()
    assert world["advanced"].status == StageEntry.Status.ADVANCED
    world["open_match"].refresh_from_db()
    assert world["open_match"].status == Match.Status.SCHEDULED
    world["event"].refresh_from_db()
    assert list(world["event"].teams.all()) == [team]

    # Without a next it goes back to the team page; a team active in no stage has nothing to withdraw.
    other = TeamFactory(league=league, name="Other")
    StageEntryFactory(stage=stage, team=other)
    response = host_client.post(_url("team_withdraw", other), {"team_code": "Other"})
    assert response["Location"] == _url("team_edit", other)
    idle = TeamFactory(league=league, name="Idle")
    page = host_client.get(_url("team_withdraw", idle)).content.decode()
    assert "is not active in any stage, so there is nothing to withdraw" in page
    assert 'name="team_code"' not in page

    # A Rescue team has runs and no stage entries: the page links its runs, stage by stage.
    rescue = LeagueFactory(tournament=league.tournament, league_type="rescue")
    runs_stage = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    rower = TeamFactory(league=rescue, name="Rower")
    RescueRunFactory(stage=runs_stage, team=rower)
    RescueRunFactory(stage=runs_stage, team=rower, status=RescueRun.Status.NO_SHOW)
    page = host_client.get(_url("team_withdraw", rower)).content.decode()
    assert "is not active in any stage" not in page and 'name="team_code"' not in page
    runs_url = reverse(
        "rescue:stage_runs",
        kwargs={"slug": league.tournament.slug, "abbrev": rescue.abbrev, "pk": runs_stage.pk},
    )
    assert f'href="{runs_url}?team={rower.pk}&amp;once=1"' in page
    assert "2 runs, 1 not finished yet." in page


def _team_with_a_published_match(league):
    """A team with one opted-in contact, a published match tomorrow and a 30-minute match
    reminder."""
    ReminderRule.objects.update_or_create(
        tournament=league.tournament,
        category=reminders.MATCH,
        discipline="",
        league=None,
        team=None,
        item_key="",
        defaults={"reminders": reminders.as_entries([30]), "minimum": []},
    )
    team = TeamFactory(league=league, name="Goners")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, team=team)
    TeamContact.objects.create(team=team, email="a@example.org")
    optins.record_optin(league.tournament, "a@example.org", source="self")
    match = MatchFactory(
        stage=stage,
        home_team=team,
        scheduled_start=timezone.now() + datetime.timedelta(days=1),
        visibility="internal",
    )
    publishing.set_visibility(league.tournament, [match.pk], "publish")
    match.refresh_from_db()
    return team, match


def test_withdraw_reminders_follow_the_published_schedule_and_the_settings(host_client, league):
    def page_for(team):
        return " ".join(host_client.get(_url("team_withdraw", team)).content.decode().split())

    # An unpublished cancel still gets reminders until it is published: reminders read the
    # published schedule, so a match cancelled but not yet published is no open match.
    NotificationSettings.objects.create(tournament=league.tournament, enabled=True)
    team, match = _team_with_a_published_match(league)
    match.status = Match.Status.CANCELLED
    match.save()
    found = consequences(team)
    assert found.matches == [] and found.reminder_count == 1
    assert "Reminders for 1 upcoming item still go out" in page_for(team)
    publishing.publish_changes(league.tournament)
    assert "No reminders are due" in page_for(team)

    # No reminders are promised when the tournament sends none.
    for enabled, reminders_enabled in ((False, True), (True, False)):
        row = NotificationSettings.objects.get(tournament=league.tournament)
        row.enabled, row.reminders_enabled = enabled, reminders_enabled
        row.save()
        team, _ = _team_with_a_published_match(LeagueFactory(tournament=league.tournament))
        assert "Reminders are switched off for this tournament, so none go out." in page_for(team)
        assert consequences(team).reminder_count == 0

    # Open rescue runs are listed and played ones are not.
    run = RescueRunFactory()
    team = TeamFactory(league=run.stage.league)
    run.team = team
    run.save()
    played = RescueRunFactory(stage=run.stage, team=team, status=RescueRun.Status.SCORED)
    StageEntryFactory(stage=run.stage, team=team)
    found = consequences(team)
    assert found.runs == [run] and played not in found.runs
    assert [e.stage for e in found.entries] == [run.stage]
