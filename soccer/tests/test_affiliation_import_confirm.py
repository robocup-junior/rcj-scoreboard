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
    referee = RefereeFactory(tournament=tournament, first_name="Mia", last_name="Schulz")
    MatchRefereeFactory(match=match, referee=referee)
    return match, referee


def _upload_referees(client, tournament, organizations):
    tournament_league = tournament.leagues.first().abbrev
    from core.referee_import import COLUMNS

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
    from core.csv_import import COLUMNS

    row = {
        "name": team.name,
        "country": str(team.country) if team.country else "SK",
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


def test_a_referee_import_lists_the_new_conflict_and_needs_the_tick(
    host_client, tournament, assigned
):
    match, referee = assigned
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    preview = _upload_referees(host_client, tournament, "Ada School")
    html = preview.content.decode()
    assert "would conflict with a team" in html and match.code in html and "Mia Schulz" in html
    assert 'name="confirm_unassign"' in html
    # Without the tick: refused, nothing written, the preview stays so the tick can follow.
    refused = _confirm_referees(host_client, tournament)
    assert "confirm the unassignments" in refused.content.decode()
    referee.refresh_from_db()
    assert referee.organizations == [] and MatchReferee.objects.filter(match=match).exists()
    assert not _unassign_entries().exists()


def test_ticking_applies_the_import_and_unassigns_with_the_derived_reason(
    host_client, tournament, assigned, host
):
    match, referee = assigned
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    version = match.version
    _upload_referees(host_client, tournament, "Ada School")
    _confirm_referees(host_client, tournament, confirm_unassign="on")
    referee.refresh_from_db()
    assert referee.organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()
    entry = _unassign_entries().get()
    assert entry.additional_data["event"] == "referee_removed"
    assert "same organization" in entry.additional_data["conflict"]
    match.refresh_from_db()
    assert match.version == version + 1


def test_a_referee_import_without_a_new_conflict_needs_no_tick(host_client, tournament, assigned):
    match, referee = assigned
    preview = _upload_referees(host_client, tournament, "Some Other School")
    assert "would conflict with a team" not in preview.content.decode()
    _confirm_referees(host_client, tournament)
    referee.refresh_from_db()
    assert referee.organizations == ["Some Other School"]
    assert MatchReferee.objects.filter(match=match).exists()


def test_a_conflict_that_appears_after_the_preview_is_refused_not_unassigned(
    host_client, tournament, assigned
):
    match, referee = assigned
    _upload_referees(host_client, tournament, "Ada School")  # no conflict at preview
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    response = _confirm_referees(host_client, tournament)
    assert any("Import refused" in m for m in _flash(response)), _flash(response)
    referee.refresh_from_db()
    assert referee.organizations == [] and MatchReferee.objects.filter(match=match).exists()


# --- the team import ------------------------------------------------------------------------


def test_a_team_import_lists_the_new_conflict_and_needs_the_tick(host_client, assigned):
    match, referee = assigned
    referee.organizations = ["Ada School"]
    referee.save()
    team = match.home_team
    preview = _upload_teams(host_client, team.league, team, "Ada School")
    html = preview.content.decode()
    assert "would conflict with these teams" in html and "Mia Schulz" in html
    refused = _confirm_teams(host_client, team.league)
    assert any("Import refused" in m for m in _flash(refused)), _flash(refused)
    team.refresh_from_db()
    assert team.organizations == [] and MatchReferee.objects.filter(match=match).exists()


def test_ticking_applies_the_team_import_and_unassigns_with_an_audit_entry(
    host_client, assigned, host
):
    match, referee = assigned
    referee.organizations = ["Ada School"]
    referee.save()
    team = match.home_team
    _upload_teams(host_client, team.league, team, "Ada School")
    _confirm_teams(host_client, team.league, confirm_unassign="on")
    assert Team.objects.get(pk=team.pk).organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()
    entry = _unassign_entries().get()
    assert entry.actor == host and entry.additional_data["event"] == "referee_removed"
    assert "same organization" in entry.additional_data["conflict"]


def test_a_team_import_that_adds_no_conflict_just_applies(host_client, assigned):
    match, _referee = assigned
    team = match.home_team
    preview = _upload_teams(host_client, team.league, team, "Ada School")
    assert "would conflict" not in preview.content.decode()
    _confirm_teams(host_client, team.league)
    assert Team.objects.get(pk=team.pk).organizations == ["Ada School"]
    assert MatchReferee.objects.filter(match=match).exists()


def test_the_preview_itself_changes_nothing(host_client, tournament, assigned):
    match, referee = assigned
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    before = LogEntry.objects.count()
    _upload_referees(host_client, tournament, "Ada School")
    assert Referee.objects.get(pk=referee.pk).organizations == []
    assert LogEntry.objects.count() == before
