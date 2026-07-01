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
