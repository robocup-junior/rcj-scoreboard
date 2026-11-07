"""View as team: staff open a team's portal through the account route and act as the team."""

from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.roles import REVIEWER_ROLE
from core.tests.factories import add_member, add_staff
from documents.models import Submission
from documents.tests.factories import (
    INPUT_QUESTION,
    REQUIRED_TEXT_QUESTION,
    portal_home_url,
    setup_document,
    setup_survey,
    team_document_url,
    team_survey_url,
)

pytestmark = pytest.mark.django_db

_BANNER = "You are viewing as {team}. Anything you do here is saved for {team} and recorded as you."


def _host(tournament):
    return add_member(tournament, TournamentMembership.Role.HOST)


def _setup(**submission_kwargs):
    tournament, team, profile = setup_document(
        REQUIRED_TEXT_QUESTION, document_kwargs=submission_kwargs
    )
    return tournament, team, profile, team_document_url(tournament, team, "account")


def test_host_sees_banner_with_exact_copy(client):
    tournament, team, _profile, url = _setup()
    client.force_login(_host(tournament))

    resp = client.get(url)

    assert resp.status_code == 200
    assert _BANNER.format(team=team.name) in resp.content.decode()
    assert resp.context["view_as_team"]["team"] == team
    assert "Closed for teams" not in resp.content.decode()
    home = portal_home_url(tournament, team, "account")
    assert "You are using your signed-in account." not in client.get(home).content.decode()


def test_back_link_follows_a_safe_back_param_and_survives_other_portal_pages(client):
    tournament, team, _profile, url = _setup()
    client.force_login(_host(tournament))
    back = reverse("documents:hub", kwargs={"slug": tournament.slug})

    resp = client.get(url, {"back": back})
    assert resp.context["view_as_team"]["back_url"] == back
    home = portal_home_url(tournament, team, "account")
    assert client.get(home).context["view_as_team"]["back_url"] == back

    resp = client.get(url, {"back": "https://evil.example/x"})
    assert resp.context["view_as_team"]["back_url"] != "https://evil.example/x"


def test_contact_sees_no_banner(client):
    tournament, team, _profile, url = _setup()
    user = _host(tournament)  # also a contact of the team: acts as the team
    team.contacts.create(email=user.email, kind="mentor")
    client.force_login(user)

    resp = client.get(url)

    assert resp.status_code == 200
    assert "You are viewing as" not in resp.content.decode()
    assert resp.context["view_as_team"] is None


def test_token_link_shows_no_banner_for_signed_in_host(client):
    tournament, team, profile, _url = _setup()
    client.force_login(_host(tournament))

    resp = client.get(team_document_url(tournament, team, profile.access_token))

    assert resp.status_code == 200
    assert "You are viewing as" not in resp.content.decode()


def test_host_upload_is_audited_as_host_for_team(client):
    tournament, team, _profile, url = _setup()
    host = _host(tournament)
    client.force_login(host)

    assert client.post(url, {"q_text": "hello"}).status_code == 302

    entries = LogEntry.objects.filter(additional_data__as_team=True)
    assert entries.exists()
    for entry in entries:
        assert entry.actor == host
        assert entry.additional_data["team"] == team.pk
        assert entry.additional_data["source"] == "portal"
    assert Submission.objects.get(portal__team=team).answers == {"q_text": "hello"}


def test_team_writes_are_not_marked_as_team(client):
    tournament, team, profile, _url = _setup()

    resp = client.post(
        team_document_url(tournament, team, profile.access_token), {"q_text": "hello"}
    )

    assert resp.status_code == 302
    assert not LogEntry.objects.filter(additional_data__as_team=True).exists()


def test_host_late_submission_is_marked_late(client):
    deadline = timezone.now() - timedelta(days=1)
    tournament, team, _profile, url = _setup(deadline=deadline)
    client.force_login(_host(tournament))

    assert client.post(url, {"q_text": "hello"}).status_code == 302

    submission = Submission.objects.get(portal__team=team)
    assert submission.late is True
    assert submission.answers == {"q_text": "hello"}


def test_closed_banner_line_after_deadline(client):
    deadline = timezone.now() - timedelta(days=1)
    tournament, _team, _profile, url = _setup(deadline=deadline)
    client.force_login(_host(tournament))

    resp = client.get(url)

    assert resp.context["view_as_team"]["closed_since"] == deadline
    assert "Closed for teams since" in resp.content.decode()


def test_reviewer_only_cannot_view_as_team(client):
    tournament, _team, _profile, url = _setup()
    client.force_login(add_staff(tournament, REVIEWER_ROLE))

    assert client.get(url).status_code == 404


def test_soccer_committee_cannot_view_rescue_team(client):
    tournament, _team, _profile, url = _setup()
    client.force_login(add_staff(tournament, "soccer.committee"))

    assert client.get(url).status_code == 404


def test_survey_closed_banner_line_after_deadline(client):
    deadline = timezone.now() - timedelta(days=1)
    tournament, _league, team, survey, _profile = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={"opens_at": deadline - timedelta(days=1), "deadline": deadline},
    )
    client.force_login(_host(tournament))

    resp = client.get(team_survey_url(tournament, team, "account", survey))

    assert resp.context["view_as_team"]["closed_since"] == deadline
    assert _BANNER.format(team=team.name) in resp.content.decode()
