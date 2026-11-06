"""#402 PR5: the team portal for soccer teams, hand-ins and the late rule."""

import datetime
import zoneinfo
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, TeamDocument
from rescue.materials import ensure_soccer_materials
from rescue.portal import get_or_create_team_profile

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    ensure_soccer_materials(league)
    return TeamFactory(league=league)


def _config(team, kind):
    return DocumentConfig.objects.get(league=team.league, template_key=kind)


def _url(team, kind, token=None, name="team_material"):
    token = token or get_or_create_team_profile(team).access_token
    return reverse(
        f"materials:{name}",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk, "token": token}
        | ({"item": _config(team, kind).pk} if kind else {}),
    )


def _set(team, kind, **fields):
    config = _config(team, kind)
    for name, value in fields.items():
        setattr(config, name, value)
    config.save()


def test_home_lists_the_materials_that_are_on(client, team):
    _set(team, "journal", requirement="off")
    page = client.get(_url(team, None, name="team_portal_home"))
    assert page.status_code == 200
    html = page.content.decode()
    for label in ("Team description paper", "Poster", "Short-form video"):
        assert label in html
    assert "Engineering journal" not in html
    assert "Required" in html and "Optional" in html and "Missing" in html


def test_link_hand_in_before_the_deadline_is_on_time(client, team):
    _set(team, "video", default_deadline=timezone.now() + timedelta(days=1))
    response = client.post(_url(team, "video"), {"link": "https://youtu.be/abc"})
    assert response.status_code == 302
    document = TeamDocument.objects.get(config=_config(team, "video"))
    assert document.answers == {"link": "https://youtu.be/abc"}
    assert document.submitted_at is not None and not document.late
    assert document.penalty_percent == 0
    html = client.get(_url(team, None, name="team_portal_home")).content.decode()
    assert "Handed in" in html


def test_a_late_hand_in_is_accepted_marked_late_and_penalised(client, team):
    _set(
        team,
        "video",
        default_deadline=timezone.now() - timedelta(hours=1),
        late_policy="accept_late",
        late_penalty_percent=20,
    )
    page = client.get(_url(team, "video")).content.decode()
    assert "still accepted and marked late" in page and "20% penalty" in page
    assert client.post(_url(team, "video"), {"link": "https://example.org/v"}).status_code == 302
    document = TeamDocument.objects.get(config=_config(team, "video"))
    assert document.late and document.penalty_percent == 20
    assert document.answers["link"] == "https://example.org/v"


def test_a_hard_close_refuses_after_the_deadline(client, team):
    _set(team, "video", default_deadline=timezone.now() - timedelta(hours=1), late_policy="closed")
    response = client.post(_url(team, "video"), {"link": "https://example.org/v"})
    assert response.status_code == 403
    assert not TeamDocument.objects.filter(
        config=_config(team, "video"), submitted_at__isnull=False
    ).exists()
    assert "Submissions closed on" in client.get(_url(team, "video")).content.decode()


def test_a_team_deadline_wins_over_the_leagues(client, team):
    _set(team, "video", default_deadline=timezone.now() + timedelta(days=5), late_policy="closed")
    profile = get_or_create_team_profile(team)
    TeamDocument.objects.create(
        profile=profile,
        config=_config(team, "video"),
        deadline=timezone.now() - timedelta(days=1),
    )
    assert client.post(_url(team, "video"), {"link": "https://example.org/v"}).status_code == 403


def test_portal_card_shows_the_deadline_in_the_tournament_timezone(client, team):
    """U009: an 18:00 Berlin deadline shows 18:00 on the team portal card."""
    tournament = team.league.tournament
    tournament.timezone = "Europe/Berlin"
    tournament.save(update_fields=["timezone"])
    deadline = datetime.datetime(2027, 11, 20, 18, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin"))
    _set(team, "video", default_deadline=deadline)
    html = client.get(_url(team, None, name="team_portal_home")).content.decode()
    assert "Due" in html and "Sat 20 Nov 18:00 Europe/Berlin" in html


def test_off_material_is_not_found_and_a_bad_link_is_refused(client, team):
    _set(team, "video", requirement="off", enabled=False)
    assert client.get(_url(team, "video")).status_code == 404
    _set(team, "video", requirement="optional", enabled=True)
    response = client.post(_url(team, "video"), {"link": "javascript:alert(1)"})
    assert response.status_code == 400
    assert not TeamDocument.objects.filter(
        config=_config(team, "video"), submitted_at__isnull=False
    ).exists()


def test_staff_edits_after_the_deadline_are_not_late(client, team):
    _set(team, "video", default_deadline=timezone.now() - timedelta(days=1), late_policy="closed")
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=team.league.tournament, role="host")
    client.force_login(host)
    url = _url(team, "video", token="account")
    assert client.post(url, {"link": "https://example.org/v"}).status_code == 302
    document = TeamDocument.objects.get(config=_config(team, "video"))
    assert not document.late


def test_account_access_for_contacts_of_soccer_teams_only(client, team):
    user = UserFactory()
    client.force_login(user)
    assert client.get(_url(team, None, token="account", name="team_portal_home")).status_code == 404
    team.contacts.create(email=user.email, kind="mentor")
    assert client.get(_url(team, None, token="account", name="team_portal_home")).status_code == 200


def test_archived_tournament_takes_no_hand_in(client, team):
    url = _url(team, "video")
    tournament = team.league.tournament
    tournament.is_archived = True
    tournament.save()
    assert client.post(url, {"link": "https://example.org/v"}).status_code == 423
    assert not TeamDocument.objects.exists()


def test_soccer_committee_creates_portal_links_rescue_committee_does_not(client, team):
    tournament = team.league.tournament
    url = reverse(
        "materials:team_portal_create", kwargs={"slug": tournament.slug, "team_pk": team.pk}
    )
    rescue_person = UserFactory()
    StaffGrant.objects.create(user=rescue_person, tournament=tournament, role="rescue.committee")
    client.force_login(rescue_person)
    assert client.post(url).status_code == 403
    soccer_person = UserFactory()
    StaffGrant.objects.create(user=soccer_person, tournament=tournament, role="soccer.committee")
    client.force_login(soccer_person)
    assert client.post(url).status_code == 302
    from rescue.models import RescueTeamProfile

    assert RescueTeamProfile.objects.filter(team=team).exists()
