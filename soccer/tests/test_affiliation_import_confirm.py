"""#382 A1: a CSV import that creates affiliation conflicts asks first, like a hand edit."""

import datetime
import io
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Team
from soccer.models import MatchReferee, Referee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def assigned(tournament, stage):
    """A scheduled match whose home team has no organization yet, and an assigned referee."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(tournament.start_date, datetime.time(10), tzinfo=tz)
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=25)
    )
    referee = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    MatchRefereeFactory(match=match, referee=referee)
    return match, referee


def _upload_referees(client, tournament, organizations):
    tournament_league = tournament.leagues.first().abbrev
    from core.referees.csv_import import COLUMNS

    row = {
        "first_name": "Mia",
        "last_name": "Schulz",
        "active": "yes",
        "organizations": organizations,
        # the referee stays eligible and available for the assigned match
        "eligible_leagues": tournament_league,
        "available_windows": f"{tournament.start_date.isoformat()} 09:00-12:00",
    }
    out = io.StringIO()
    out.write(",".join(COLUMNS) + "\n")
    out.write(",".join(row.get(c, "") for c in COLUMNS) + "\n")
    return client.post(
        reverse("tournament:referee_import", kwargs={"slug": tournament.slug}),
        {"file": SimpleUploadedFile("refs.csv", out.getvalue().encode())},
    )


def _confirm_referees(client, tournament, **data):
    stash = client.session[f"referee_import:{tournament.pk}"]
    return client.post(
        reverse("tournament:referee_import_confirm", kwargs={"slug": tournament.slug}),
        {"preview_id": stash["preview_id"], "confirm_overwrite": "on", **data},
        follow=True,
    )


def _upload_teams(client, league, team, organizations):
    from core.teams.csv_import import COLUMNS

    row = {
        "name": team.name,
        "organizations": organizations,
    }
    out = io.StringIO()
    out.write(",".join(COLUMNS) + "\n")
    out.write(",".join(row.get(c, "") for c in COLUMNS) + "\n")
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return client.post(
        reverse("tournament:team_import", kwargs=kwargs),
        {"csv_file": SimpleUploadedFile("teams.csv", out.getvalue().encode())},
    )


def _confirm_teams(client, league, **data):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return client.post(reverse("tournament:team_import_confirm", kwargs=kwargs), data, follow=True)


def _flash(response):
    return [m.message for m in response.context["messages"]]


def _unassign_entries():
    return LogEntry.objects.filter(
        content_type__model="matchreferee", action=LogEntry.Action.DELETE
    )


# --- the referee import ---------------------------------------------------------------------


@pytest.mark.sweep
def test_a_referee_import_asks_for_a_tick_only_for_a_new_conflict(
    host_client, tournament, assigned, host
):
    match, referee = assigned
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    # No new conflict: the preview itself changes nothing, and no tick is needed.
    before = LogEntry.objects.count()
    preview = _upload_referees(host_client, tournament, "Some Other School")
    assert "would conflict with a team" not in preview.content.decode()
    assert Referee.objects.get(pk=referee.pk).organizations == []
    assert LogEntry.objects.count() == before
    _confirm_referees(host_client, tournament)
    referee.refresh_from_db()
    assert referee.organizations == ["Some Other School"]
    assert MatchReferee.objects.filter(match=match).exists()

    # A new conflict is listed and needs the tick; without it nothing is written.
    version = match.version
    html = _upload_referees(host_client, tournament, "Ada School").content.decode()
    assert "would conflict with a team" in html and match.code in html and "Mia Schulz" in html
    assert 'name="confirm_unassign"' in html
    refused = _confirm_referees(host_client, tournament)
    assert "confirm the unassignments" in refused.content.decode()
    referee.refresh_from_db()
    assert referee.organizations == ["Some Other School"]
    assert MatchReferee.objects.filter(match=match).exists()
    assert not _unassign_entries().exists()
    # Ticking applies the import and unassigns with the derived reason.
    _confirm_referees(host_client, tournament, confirm_unassign="on")
    referee.refresh_from_db()
    assert referee.organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()
    entry = _unassign_entries().get()
    assert entry.additional_data["event"] == "referee_removed"
    assert "same organization" in entry.additional_data["conflict"]
    match.refresh_from_db()
    assert match.version == version + 1

    # A conflict that appears after the preview is refused, not unassigned.
    team.organizations = ["Zed School"]
    team.save()
    MatchRefereeFactory(match=match, referee=referee)
    _upload_referees(host_client, tournament, "Cee School")  # no conflict at preview
    team.organizations = ["Cee School"]
    team.save()
    response = _confirm_referees(host_client, tournament)
    assert any("Import refused" in m for m in _flash(response)), _flash(response)
    referee.refresh_from_db()
    assert referee.organizations == ["Ada School"]
    assert MatchReferee.objects.filter(match=match).exists()


# --- the team import ------------------------------------------------------------------------


def test_a_team_import_asks_for_a_tick_only_for_a_new_conflict(host_client, assigned, host):
    match, referee = assigned
    team = match.home_team
    league = team.league
    # No new conflict: it just applies.
    preview = _upload_teams(host_client, league, team, "Other School")
    assert "would conflict" not in preview.content.decode()
    _confirm_teams(host_client, league)
    assert Team.objects.get(pk=team.pk).organizations == ["Other School"]
    assert MatchReferee.objects.filter(match=match).exists()

    referee.organizations = ["Ada School"]
    referee.save()
    html = _upload_teams(host_client, league, team, "Ada School").content.decode()
    assert "would conflict with these teams" in html and "Mia Schulz" in html
    refused = _confirm_teams(host_client, league)
    assert any("Import refused" in m for m in _flash(refused)), _flash(refused)
    assert Team.objects.get(pk=team.pk).organizations == ["Other School"]
    assert MatchReferee.objects.filter(match=match).exists()
    # Ticking applies the import and unassigns with an audit entry.
    _upload_teams(host_client, league, team, "Ada School")
    _confirm_teams(host_client, league, confirm_unassign="on")
    assert Team.objects.get(pk=team.pk).organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()
    entry = _unassign_entries().get()
    assert entry.actor == host and entry.additional_data["event"] == "referee_removed"
    assert "same organization" in entry.additional_data["conflict"]
