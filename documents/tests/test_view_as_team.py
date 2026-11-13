"""View as team: staff open a team's portal and act as the team, under a banner."""

from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.roles import REVIEWER_ROLES, Sport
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
    tournament, team, contact = setup_document(
        REQUIRED_TEXT_QUESTION, document_kwargs=submission_kwargs
    )
    return tournament, team, contact, team_document_url(tournament, team)


def test_host_sees_banner_with_exact_copy(client):
    tournament, team, _contact, url = _setup()
    client.force_login(_host(tournament))

    resp = client.get(url)

    assert resp.status_code == 200
    assert _BANNER.format(team=team.name) in resp.content.decode()
    assert resp.context["view_as_team"]["team"] == team
    assert "Closed for teams" not in resp.content.decode()
    home = portal_home_url(tournament, team)
    assert "You are using your signed-in account." not in client.get(home).content.decode()


def test_back_link_follows_a_safe_next_param_and_survives_other_portal_pages(client):
    tournament, team, _contact, url = _setup()
    client.force_login(_host(tournament))
    back = reverse("documents:hub", kwargs={"slug": tournament.slug})

    resp = client.get(url, {"next": back})
    assert resp.context["view_as_team"]["back_url"] == back
    home = portal_home_url(tournament, team)
    assert client.get(home).context["view_as_team"]["back_url"] == back

    resp = client.get(url, {"next": "https://evil.example/x"})
    assert resp.context["view_as_team"]["back_url"] != "https://evil.example/x"


def test_a_contact_sees_no_banner(client):
    _tournament, _team, contact, url = _setup()
    client.force_login(contact)

    resp = client.get(url)

    assert resp.status_code == 200
    assert "You are viewing as" not in resp.content.decode()
    assert resp.context["view_as_team"] is None


def test_a_host_who_is_also_a_contact_is_the_team(client):
    tournament, team, _contact, url = _setup()
    host = _host(tournament)
    team.contacts.create(email=host.email, kind="member")
    client.force_login(host)

    resp = client.get(url)

    assert resp.status_code == 200
    assert "You are viewing as" not in resp.content.decode()


def test_the_banner_names_the_page_it_leads_back_to(client):
    tournament, team, _contact, url = _setup()
    client.force_login(_host(tournament))
    slug = tournament.slug
    cases = {
        reverse("tournament:team_list_all", kwargs={"slug": slug}): "Teams",
        reverse("cabinet:team", kwargs={"slug": slug, "team_pk": team.pk}): "Cabinet",
        reverse("documents:hub", kwargs={"slug": slug}): "Documents",
        reverse("core:my_teams"): "the team list",
    }
    for back, label in cases.items():
        client.get(url, {"next": back})
        html = client.get(url).content.decode()
        assert f'<a href="{back}">Back to {label}</a>' in html, back


def test_view_as_team_banner_and_audit_actor(client):
    tournament, team, _contact, url = _setup()
    host = _host(tournament)
    client.force_login(host)

    page = client.get(url)
    assert _BANNER.format(team=team.name) in page.content.decode()
    assert client.post(url, {"q_text": "hello"}).status_code == 302

    entry = LogEntry.objects.filter(additional_data__as_team=True).first()
    assert entry.additional_data["as_team"] is True
    assert entry.actor == host


def test_host_upload_is_audited_as_host_for_team(client):
    tournament, team, _contact, url = _setup()
    host = _host(tournament)
    client.force_login(host)

    assert client.post(url, {"q_text": "hello"}).status_code == 302

    entries = LogEntry.objects.filter(additional_data__as_team=True)
    assert entries.exists()
    for entry in entries:
        assert entry.actor == host
        assert entry.additional_data["team"] == team.pk
        assert entry.additional_data["source"] == "portal"
    assert Submission.objects.get(team=team).answers == {"q_text": "hello"}
    assert Submission.objects.get(team=team).versions.get().saved_by == host


def test_team_writes_are_not_marked_as_team(client):
    _tournament, team, contact, url = _setup()
    client.force_login(contact)

    resp = client.post(url, {"q_text": "hello"})

    assert resp.status_code == 302
    assert not LogEntry.objects.filter(additional_data__as_team=True).exists()
    entry = LogEntry.objects.filter(additional_data__source="portal").first()
    assert entry is not None and entry.actor == contact
    assert Submission.objects.get(team=team).versions.get().saved_by is None


def test_host_late_submission_is_marked_late(client):
    deadline = timezone.now() - timedelta(days=1)
    tournament, team, _contact, url = _setup(deadline=deadline)
    client.force_login(_host(tournament))

    assert client.post(url, {"q_text": "hello"}).status_code == 302

    submission = Submission.objects.get(team=team)
    assert submission.late is True
    assert submission.answers == {"q_text": "hello"}


def test_closed_banner_line_after_deadline(client):
    deadline = timezone.now() - timedelta(days=1)
    tournament, _team, _contact, url = _setup(deadline=deadline)
    client.force_login(_host(tournament))

    resp = client.get(url)

    assert resp.context["view_as_team"]["closed_since"] == deadline
    assert "Closed for teams since" in resp.content.decode()


def test_reviewer_only_cannot_view_as_team(client):
    tournament, _team, _contact, url = _setup()
    client.force_login(add_staff(tournament, REVIEWER_ROLES[Sport.RESCUE]))

    assert client.get(url).status_code == 404


def test_soccer_committee_cannot_view_rescue_team(client):
    tournament, _team, _contact, url = _setup()
    client.force_login(add_staff(tournament, "soccer.committee"))

    assert client.get(url).status_code == 404


def test_survey_closed_banner_line_after_deadline(client):
    deadline = timezone.now() - timedelta(days=1)
    tournament, _league, team, survey, _contact = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={"opens_at": deadline - timedelta(days=1), "deadline": deadline},
    )
    client.force_login(_host(tournament))

    resp = client.get(team_survey_url(tournament, team, survey))

    assert resp.context["view_as_team"]["closed_since"] == deadline
    assert _BANNER.format(team=team.name) in resp.content.decode()
