"""#382 A4: an affiliation edit that creates a conflict with assigned referees asks first."""

import datetime

import pytest
from auditlog.models import LogEntry

from core.tests.person_page_helpers import person_page_data, person_url
from soccer.models import MatchReferee
from soccer.tests.audit_helpers import log_entries
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.facets import scenario
from tests.helpers import at, change, team_edit_token, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def assigned(tournament, stage):
    """A scheduled match with a home team and a referee assigned, no conflict yet."""
    match = MatchFactory(
        stage=stage, scheduled_start=at(tournament, 9), duration=datetime.timedelta(minutes=25)
    )
    referee = RefereeFactory(tournament=tournament, organizations=["Ada School"])
    MatchRefereeFactory(match=match, referee=referee)
    return match, referee


def _team_url(match):
    return url("team_edit", match.home_team)


def _team_post(match, **extra):
    team = match.home_team
    return {
        "name": team.name,
        "start_number": team.start_number or "",
        "seed": team.seed or "",
        "organizations": "Ada School",
        "token": team_edit_token(team),
        "contacts-TOTAL_FORMS": 0,
        "contacts-INITIAL_FORMS": 0,
        "contacts-MIN_NUM_FORMS": 0,
        "contacts-MAX_NUM_FORMS": 1000,
        **extra,
    }


def facet_a_team_edit_that_creates_a_conflict_asks_before_unassigning(host_client, assigned):
    match, referee = assigned
    response = host_client.post(_team_url(match), _team_post(match))
    assert response.status_code == 200
    assert b"data-affiliation-confirm" in response.content
    match.home_team.refresh_from_db()
    assert match.home_team.organizations == []  # nothing saved
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def facet_confirming_saves_and_unassigns_with_an_audit_entry(host_client, assigned, host):
    match, _referee = assigned
    version = match.version
    response = host_client.post(
        _team_url(match), _team_post(match, unassign_matches=str(match.pk), unassign_step="1")
    )
    assert response.status_code == 302
    match.home_team.refresh_from_db()
    assert match.home_team.organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()
    entry = log_entries(MatchReferee, LogEntry.Action.DELETE).get()
    assert entry.actor == host and entry.additional_data["event"] == "referee_removed"
    match.refresh_from_db()
    assert match.version == version + 1


def facet_an_edit_that_creates_no_conflict_just_saves(host_client, assigned):
    match, referee = assigned
    post = _team_post(match, organizations="Other School")
    assert host_client.post(_team_url(match), post).status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def facet_a_conflict_that_already_existed_is_not_asked_about_again(host_client, assigned):
    match, referee = assigned
    team = match.home_team
    # a host confirmed this assignment despite the conflict
    change(team, organizations=["Ada School"])
    post = _team_post(match, name="Renamed")
    assert host_client.post(_team_url(match), post).status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def facet_the_switch_off_means_no_question(host_client, assigned, tournament):
    match, referee = assigned
    change(tournament.schedule_template, conflict_rule_organization=False)
    assert host_client.post(_team_url(match), _team_post(match)).status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def _referee_post(referee, **extra):
    """The person's page with the card's organization changed (``extra``: the confirm step)."""
    card = {"leagues": [referee.tournament.leagues.first().pk], "organizations": "Ada School"}
    return {**person_page_data(referee.person, card), **extra}


def facet_a_referee_card_edit_that_creates_a_conflict_asks_then_unassigns(
    host_client, tournament, stage
):
    team_org = "Ada School"
    match = MatchFactory(
        stage=stage,
        scheduled_start=at(tournament, 9),
        duration=datetime.timedelta(minutes=25),
    )
    change(match.home_team, organizations=[team_org])
    referee = RefereeFactory(tournament=tournament, organizations=["Elsewhere"])
    MatchRefereeFactory(match=match, referee=referee)
    url = person_url(tournament, referee.person)
    first = host_client.post(url, _referee_post(referee))
    assert first.status_code == 200 and b"unassign-confirm" in first.content
    referee.refresh_from_db()
    assert referee.organizations == ["Elsewhere"]
    second = host_client.post(
        url, _referee_post(referee, unassign_matches=str(match.pk), unassign_step="1")
    )
    assert second.status_code == 302
    referee.refresh_from_db()
    assert referee.organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()


def facet_the_referee_page_lists_the_derived_conflicts(host_client, tournament, stage):
    team = MatchFactory(stage=stage).home_team
    change(team, organizations=["Ada School"], regions=[])
    referee = RefereeFactory(tournament=tournament, organizations=["ada school"])
    url = person_url(tournament, referee.person)
    html = host_client.get(url).content.decode()
    assert "data-derived-conflicts" in html and team.name in html and "same organization" in html


def facet_v1_14_a_team_edit_without_referee_rights_saves_and_does_not_unassign(
    host_client, assigned, monkeypatch
):
    from django.contrib.messages import get_messages

    from core.roles import Cap
    from core.scopes import StaffSnapshot

    original = StaffSnapshot.caps
    monkeypatch.setattr(
        StaffSnapshot,
        "caps",
        lambda self, *args, **kwargs: original(self, *args, **kwargs) - {Cap.REFEREES_MANAGE},
    )
    match, referee = assigned

    response = host_client.post(_team_url(match), _team_post(match))

    assert response.status_code == 302
    match.home_team.refresh_from_db()
    assert match.home_team.organizations == ["Ada School"]  # saved
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()  # not unassigned
    assert "conflict" in " ".join(str(m) for m in get_messages(response.wsgi_request))
    assert not log_entries(MatchReferee, LogEntry.Action.DELETE).exists()


def facet_v1_19_the_import_preview_only_reads_the_assignments_of_the_rows_in_the_file(assigned):
    from soccer.referees.assignments import affiliation_conflicts_if

    match, _referee = assigned
    team = match.home_team

    def rename_school():
        change(team, organizations=["Ada School"])

    teams = team.league.teams
    outside = affiliation_conflicts_if(teams.filter(pk=team.pk + 1000), rename_school)
    inside = affiliation_conflicts_if(teams.filter(pk=team.pk), rename_school)
    everything = affiliation_conflicts_if(team.league.tournament, rename_school)

    assert outside == []
    assert inside == everything and len(inside) == 1


test_affiliation_confirm = scenario("host_client", "stage")
