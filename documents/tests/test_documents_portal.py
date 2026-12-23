"""The team portal for soccer teams: hand-ins and the late rule, as a signed-in team contact."""

import datetime
import zoneinfo
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import Submission
from documents.tests.factories import (
    document_of,
    portal_answer,
    portal_submit,
    seed_standard,
    team_contact,
)
from tests.world import module_world

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def build():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    seed_standard(league)
    return TeamFactory(league=league)


world = module_world(build)


@pytest.fixture
def team(world):
    return world


@pytest.fixture(autouse=True)
def contact(client, team):
    """Every test here is the team's contact, signed in (the portal has no private link)."""
    user = team_contact(team)
    client.force_login(user)
    return user


def _config(team, kind):
    return document_of(team.league, kind)


def _url(team, kind, name="document"):
    return reverse(
        f"portal:{name}",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk}
        | ({"pk": _config(team, kind).pk} if kind else {}),
    )


def _set(team, kind, **fields):
    config = _config(team, kind)
    for name, value in fields.items():
        setattr(config, name, value)
    config.save()


def _answer(client, team, value):
    return portal_answer(client, _url(team, "video", name="answer"), "link", value)


def _submit(client, team):
    return portal_submit(client, _url(team, "video", name="submit"))


def _config(team, kind):
    return document_of(team.league, kind)


def _url(team, kind, name="document"):
    return reverse(
        f"portal:{name}",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk}
        | ({"pk": _config(team, kind).pk} if kind else {}),
    )


def _set(team, kind, **fields):
    config = _config(team, kind)
    for name, value in fields.items():
        setattr(config, name, value)
    config.save()


def _answer(client, team, value):
    return portal_answer(client, _url(team, "video", name="answer"), "link", value)


def _submit(client, team):
    return portal_submit(client, _url(team, "video", name="submit"))


def test_a_contact_hands_in_on_time_late_or_not_at_all_by_the_documents_deadline_rule(client, team):
    """One team and one document through every deadline rule: slow because each step is a few
    requests, and they share the team's document."""
    _set(team, "video", requirement="optional")
    page = client.get(_url(team, None, name="documents"))
    assert page.status_code == 200
    html = page.content.decode()
    for label in ("Team description paper", "Poster", "Short-form video"):
        assert label in html
    assert "Required" in html and "Optional" in html and "Missing" in html

    _set(team, "video", default_deadline=timezone.now() + timedelta(days=1))
    assert _answer(client, team, "https://youtu.be/abc").status_code == 200
    assert _submit(client, team).status_code == 200
    document = Submission.objects.get(document=_config(team, "video"))
    assert document.answers == {"link": "https://youtu.be/abc"}
    assert document.submitted_at is not None and not document.late
    assert document.penalty_percent == 0
    html = client.get(_url(team, None, name="documents")).content.decode()
    assert "Handed in" in html
    Submission.objects.all().delete()

    _set(
        team,
        "video",
        default_deadline=timezone.now() - timedelta(hours=1),
        late_policy="accept_late",
        late_penalty_percent=20,
    )
    page = client.get(_url(team, "video")).content.decode()
    assert "still accepted and marked late" in page and "20% penalty" in page
    assert _answer(client, team, "https://example.org/v").status_code == 200
    assert _submit(client, team).status_code == 200
    document = Submission.objects.get(document=_config(team, "video"))
    assert document.late and document.penalty_percent == 20
    assert document.answers["link"] == "https://example.org/v"
    Submission.objects.all().delete()

    _set(team, "video", late_policy="closed")
    response = _answer(client, team, "https://example.org/v")
    assert response.status_code == 409
    assert not Submission.objects.filter(
        document=_config(team, "video"), submitted_at__isnull=False
    ).exists()
    assert "Submissions closed on" in client.get(_url(team, "video")).content.decode()

    _set(team, "video", default_deadline=timezone.now() + timedelta(days=5))
    Submission.objects.update_or_create(
        team=team,
        document=_config(team, "video"),
        defaults={"deadline": timezone.now() - timedelta(days=1)},
    )
    assert _answer(client, team, "https://example.org/v").status_code == 409, (
        "a team deadline wins over the league's"
    )
    Submission.objects.all().delete()

    # U009: an 18:00 Berlin deadline shows 18:00 on the team portal card.
    tournament = team.league.tournament
    tournament.timezone = "Europe/Berlin"
    tournament.save(update_fields=["timezone"])
    deadline = datetime.datetime(2027, 11, 20, 18, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin"))
    _set(team, "video", default_deadline=deadline)
    html = client.get(_url(team, None, name="documents")).content.decode()
    assert "Due" in html and "Sat 20 Nov 18:00 Europe/Berlin" in html

    _set(team, "video", requirement="off")
    assert client.get(_url(team, "video")).status_code == 404
    _set(team, "video", requirement="optional")
    response = _answer(client, team, "javascript:alert(1)")
    assert response.status_code == 400
    assert not Submission.objects.filter(
        document=_config(team, "video"), submitted_at__isnull=False
    ).exists()

    _set(team, "video", default_deadline=timezone.now() - timedelta(days=1), late_policy="closed")
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    client.force_login(host)  # not a contact: staff, viewing as the team
    assert _answer(client, team, "https://example.org/v").status_code == 200
    assert _submit(client, team).status_code == 200
    document = Submission.objects.get(document=_config(team, "video"))
    assert document.late
