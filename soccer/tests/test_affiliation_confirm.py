"""#382 A4: an affiliation edit that creates a conflict with assigned referees asks first."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from soccer.models import MatchReferee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def assigned(tournament, stage):
    """A scheduled match with a home team and a referee assigned, no conflict yet."""
    start = datetime.datetime.combine(tournament.start_date, datetime.time(9), tzinfo=datetime.UTC)
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=25)
    )
    referee = RefereeFactory(tournament=tournament, organizations=["Ada School"])
    MatchRefereeFactory(match=match, referee=referee)
    return match, referee


def _team_url(match):
    team = match.home_team
    return reverse(
        "tournament:team_edit",
        kwargs={
            "slug": team.league.tournament.slug,
            "abbrev": team.league.abbrev,
            "pk": team.pk,
        },
    )


def _team_post(match, **extra):
    team = match.home_team
    return {
        "name": team.name,
        "country": team.country or "SK",
        "start_number": team.start_number or "",
        "seed": team.seed or "",
        "organizations": "Ada School",
        "contacts-TOTAL_FORMS": 0,
        "contacts-INITIAL_FORMS": 0,
        "contacts-MIN_NUM_FORMS": 0,
        "contacts-MAX_NUM_FORMS": 1000,
        **extra,
    }


def test_a_team_edit_that_creates_a_conflict_asks_before_unassigning(host_client, assigned):
    match, referee = assigned
    response = host_client.post(_team_url(match), _team_post(match))
    assert response.status_code == 200
    assert b"data-affiliation-confirm" in response.content
    match.home_team.refresh_from_db()
    assert match.home_team.organizations == []  # nothing saved
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def test_confirming_saves_and_unassigns_with_an_audit_entry(host_client, assigned, host):
    match, _referee = assigned
    version = match.version
    response = host_client.post(
        _team_url(match), _team_post(match, unassign_matches=str(match.pk), unassign_step="1")
    )
    assert response.status_code == 302
    match.home_team.refresh_from_db()
    assert match.home_team.organizations == ["Ada School"]
    assert not MatchReferee.objects.filter(match=match).exists()
    entry = LogEntry.objects.filter(
        content_type__model="matchreferee", action=LogEntry.Action.DELETE
    ).get()
    assert entry.actor == host and entry.additional_data["event"] == "referee_removed"
    match.refresh_from_db()
    assert match.version == version + 1


def test_an_edit_that_creates_no_conflict_just_saves(host_client, assigned):
    match, referee = assigned
    post = _team_post(match, organizations="Other School")
    assert host_client.post(_team_url(match), post).status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def test_a_conflict_that_already_existed_is_not_asked_about_again(host_client, assigned):
    match, referee = assigned
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()  # a host confirmed this assignment despite the conflict
    post = _team_post(match, name="Renamed")
    assert host_client.post(_team_url(match), post).status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def test_the_switch_off_means_no_question(host_client, assigned, tournament):
    match, referee = assigned
    template = tournament.schedule_template
    template.conflict_rule_organization = False
    template.save()
    assert host_client.post(_team_url(match), _team_post(match)).status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def _referee_post(referee, **extra):
    return {
        "leagues": [referee.tournament.leagues.first().pk],
        "first_name": referee.first_name,
        "last_name": referee.last_name,
        "active": "on",
        "organizations": "Ada School",
        **extra,
    }


def test_a_referee_edit_that_creates_a_conflict_asks_then_unassigns(host_client, tournament, stage):
    team_org = "Ada School"
    match = MatchFactory(
        stage=stage,
        scheduled_start=datetime.datetime.combine(
            tournament.start_date, datetime.time(9), tzinfo=datetime.UTC
        ),
        duration=datetime.timedelta(minutes=25),
    )
    team = match.home_team
    team.organizations = [team_org]
    team.save()
    referee = RefereeFactory(tournament=tournament, organizations=["Elsewhere"])
    MatchRefereeFactory(match=match, referee=referee)
    url = reverse("tournament:referee_edit", kwargs={"slug": tournament.slug, "pk": referee.pk})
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


def test_the_referee_page_lists_the_derived_conflicts(host_client, tournament, stage):
    team = MatchFactory(stage=stage).home_team
    team.organizations = ["Ada School"]
    team.regions = []
    team.save()
    referee = RefereeFactory(tournament=tournament, organizations=["ada school"])
    url = reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    html = host_client.get(url).content.decode()
    assert "data-derived-conflicts" in html and team.name in html and "same organization" in html


def test_v1_14_a_team_edit_without_referee_rights_saves_and_does_not_unassign(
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
    assert not LogEntry.objects.filter(
        content_type__model="matchreferee", action=LogEntry.Action.DELETE
    ).exists()


def test_v1_14_a_rescue_team_edit_takes_no_tournament_lock(host_client, monkeypatch):
    from core.models import League
    from core.tests.factories import LeagueFactory, TeamFactory
    from core.views import team as team_views

    league = LeagueFactory(league_type=League.Type.RESCUE)
    team = TeamFactory(league=league)
    calls = []
    monkeypatch.setattr(team_views, "lock_tournament", lambda pk: calls.append(pk))
    from tests.helpers import make_caller

    host_client.force_login(make_caller("host", league.tournament))

    response = host_client.post(
        reverse(
            "tournament:team_edit",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": team.pk},
        ),
        {
            "name": team.name,
            "country": team.country or "SK",
            "start_number": team.start_number or "",
            "seed": team.seed or "",
            "contacts-TOTAL_FORMS": 0,
            "contacts-INITIAL_FORMS": 0,
            "contacts-MIN_NUM_FORMS": 0,
            "contacts-MAX_NUM_FORMS": 1000,
        },
    )

    assert response.status_code == 302
    assert calls == []


def test_v1_19_the_import_preview_only_reads_the_assignments_of_the_rows_in_the_file(assigned):
    from soccer.assignments import affiliation_conflicts_if

    match, _referee = assigned
    team = match.home_team

    def change():
        team.organizations = ["Ada School"]
        team.save()

    tournament_id = team.league.tournament_id
    outside = affiliation_conflicts_if(tournament_id, change, team_ids=[team.pk + 1000])
    inside = affiliation_conflicts_if(tournament_id, change, team_ids=[team.pk])
    everything = affiliation_conflicts_if(tournament_id, change)

    assert outside == []
    assert inside == everything and len(inside) == 1
