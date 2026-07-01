import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TournamentMembershipFactory, UserFactory
from soccer.models import MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    StageFactory,
)


def _wire(client):
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    referee = RefereeFactory(tournament=tournament)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    return tournament, match, referee


@pytest.mark.django_db
def test_host_can_assign_and_remove(client):
    tournament, match, referee = _wire(client)
    assign_url = reverse(
        "soccer:match_referee_assign", kwargs={"slug": tournament.slug, "code": match.code}
    )
    resp = client.post(assign_url, {"referee": referee.pk, "role": "main"})
    assert resp.status_code == 302
    mr = MatchReferee.objects.get(match=match, referee=referee)
    assert mr.role == "main"

    remove_url = reverse(
        "soccer:match_referee_remove",
        kwargs={"slug": tournament.slug, "code": match.code, "mr_pk": mr.pk},
    )
    resp = client.post(remove_url)
    assert resp.status_code == 302
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()


@pytest.mark.django_db
def test_assigned_referee_cannot_assign(client):
    """A referee with per-match edit access is NOT allowed to assign."""
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    ref_user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=ref_user)
    MatchRefereeFactory(match=match, referee=referee)  # assigned to THIS match
    other = RefereeFactory(tournament=tournament)
    client.force_login(ref_user)
    url = reverse(
        "soccer:match_referee_assign", kwargs={"slug": tournament.slug, "code": match.code}
    )
    resp = client.post(url, {"referee": other.pk, "role": "main"})
    assert resp.status_code == 403


@pytest.mark.django_db
def test_match_edit_shows_referee_section_for_host(client):
    tournament, match, referee = _wire(client)
    # assign one referee so the assignee list + a warning render
    client.post(
        reverse(
            "soccer:match_referee_assign",
            kwargs={"slug": tournament.slug, "code": match.code},
        ),
        {"referee": referee.pk, "role": "main"},
    )
    resp = client.get(
        reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})
    )
    body = resp.content.decode()
    assert "Referees" in body
    assert str(referee) in body
    assert "No availability window" in body  # soft warning shown inline


@pytest.mark.django_db
def test_referee_section_hidden_from_assigned_referee(client):
    stage = StageFactory()
    tournament = stage.league.tournament
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    match = MatchFactory(stage=stage, scheduled_start=start)
    ref_user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=ref_user)
    MatchRefereeFactory(match=match, referee=referee)
    client.force_login(ref_user)
    resp = client.get(
        reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})
    )
    assert resp.status_code == 200
    # The add form action URL must not be present for a non-editor referee.
    assert "referees/assign/" not in resp.content.decode()
