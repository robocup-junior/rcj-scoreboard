"""One reviewer role per sport, each mirrored into its own sport's leagues."""

import pytest
from django.urls import reverse

from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from documents.models import Reviewer
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    rescue = LeagueFactory(tournament=tournament, abbrev="RES", league_type=League.Type.RESCUE)
    return tournament, soccer, rescue


def test_new_soccer_league_gets_reviewer_rows(client, world):
    tournament, _soccer, _rescue = world
    reviewer = UserFactory()
    give_permission(reviewer, tournament, "soccer.reviewer")
    from tests.helpers import make_caller

    host = make_caller("host", tournament)
    client.force_login(host)
    response = client.post(
        reverse("tournament:league_create", kwargs={"slug": tournament.slug}),
        {
            "name": "Open",
            "abbrev": "OPN",
            "league_type": "soccer",
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "bye_home_goals": 10,
        },
    )
    assert response.status_code == 302, response.content[:500]
    created = League.objects.get(tournament=tournament, abbrev="OPN")
    assert Reviewer.objects.filter(user=reviewer, league=created).exists()
