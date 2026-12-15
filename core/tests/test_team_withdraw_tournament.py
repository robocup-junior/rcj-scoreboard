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
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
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


def test_the_team_page_has_a_withdraw_button_not_a_checkbox(host_client, world):
    team = world["team"]
    body = host_client.get(_url("team_edit", team)).content.decode()
    assert (
        f'<a class="btn btn-outline-warning ms-auto" id="team-withdraw" '
        f'href="{_url("team_withdraw", team)}">Withdraw from tournament</a>' in body
    )
    assert 'type="checkbox" name="withdraw' not in body


def test_the_confirmation_lists_what_changes_and_changes_nothing(host_client, world):
    team = world["team"]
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


def test_a_wrong_team_code_withdraws_nothing(host_client, world):
    team = world["team"]
    response = host_client.post(_url("team_withdraw", team), {"team_code": "goners"})
    assert response.status_code == 200
    assert "Type &#x27;Goners&#x27; exactly to confirm." in response.content.decode()
    assert StageEntry.objects.filter(team=team, status=StageEntry.Status.ACTIVE).count() == 2


def test_typing_the_team_code_withdraws_it_from_every_stage_and_nothing_else(host_client, world):
    team = world["team"]
    response = host_client.post(_url("team_withdraw", team), {"team_code": " Goners "})
    assert response.status_code == 302
    assert response["Location"] == _url("team_edit", team)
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


def test_a_next_link_brings_the_withdrawal_back_to_that_page(host_client, world, stage):
    team = world["team"]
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
    response = host_client.post(
        _url("team_withdraw", team), {"team_code": "Goners", "next": fixtures}
    )
    assert response["Location"] == fixtures


def test_a_team_active_in_no_stage_has_nothing_to_withdraw(host_client, league):
    team = TeamFactory(league=league, name="Idle")
    page = host_client.get(_url("team_withdraw", team)).content.decode()
    assert "is not active in any stage, so there is nothing to withdraw" in page
    assert 'name="team_code"' not in page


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


def test_an_unpublished_cancel_still_gets_reminders_until_it_is_published(host_client, league):
    """Reminders read the published schedule: a match cancelled but not yet published is no
    open match, but its reminder still goes out until the cancel is published."""
    NotificationSettings.objects.create(tournament=league.tournament, enabled=True)
    team, match = _team_with_a_published_match(league)
    match.status = Match.Status.CANCELLED
    match.save()
    found = consequences(team)
    assert found.matches == [] and found.reminder_count == 1
    page = " ".join(host_client.get(_url("team_withdraw", team)).content.decode().split())
    assert "Reminders for 1 upcoming item still go out" in page

    publishing.publish_changes(league.tournament)
    page = " ".join(host_client.get(_url("team_withdraw", team)).content.decode().split())
    assert "No reminders are due" in page


@pytest.mark.parametrize("enabled, reminders_enabled", [(False, True), (True, False)])
def test_no_reminders_are_promised_when_the_tournament_sends_none(
    host_client, league, enabled, reminders_enabled
):
    NotificationSettings.objects.create(
        tournament=league.tournament, enabled=enabled, reminders_enabled=reminders_enabled
    )
    team, _ = _team_with_a_published_match(league)
    page = " ".join(host_client.get(_url("team_withdraw", team)).content.decode().split())
    assert "Reminders are switched off for this tournament, so none go out." in page
    assert consequences(team).reminder_count == 0


def test_open_rescue_runs_are_listed_and_played_ones_are_not():
    run = RescueRunFactory()
    team = TeamFactory(league=run.stage.league)
    run.team = team
    run.save()
    played = RescueRunFactory(stage=run.stage, team=team, status=RescueRun.Status.SCORED)
    StageEntryFactory(stage=run.stage, team=team)
    found = consequences(team)
    assert found.runs == [run] and played not in found.runs
    assert [e.stage for e in found.entries] == [run.stage]
