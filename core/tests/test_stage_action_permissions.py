"""The host stage actions refuse a stage that belongs to another league."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db

GET_URLS = [
    "tournament:stage_plan_fixtures_confirm",
    "tournament:stage_generate_fixtures_confirm",
    "tournament:stage_next_round_confirm",
    "tournament:stage_next_round",
    "tournament:stage_autoplace_confirm",
    "soccer:advance_preview",
    "soccer:advance_report",
    "soccer:advance_placement",
    "tournament:stage_create_next",
]
POST_ONLY_URLS = ["soccer:advance_confirm", "soccer:advance_teams"]
# The old auto-place report redirects to Progress (#376), behind the same gate.
REDIRECT_URLS = [
    "tournament:stage_autoplace_report",
    # A stage nothing can be advanced into sends the host back to the Teams step.
    "soccer:advance_seeding",
    "soccer:advance_pairings",
    "soccer:advance_generate",
]


def _url(name, stage, abbrev=None):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": abbrev or stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


@pytest.mark.parametrize("name", GET_URLS + POST_ONLY_URLS + REDIRECT_URLS)
def test_stage_under_another_league_404s(host_client, stage, name):
    other = LeagueFactory(tournament=stage.league.tournament, abbrev="VIS")
    method = host_client.post if name in POST_ONLY_URLS else host_client.get
    assert method(_url(name, stage, abbrev=other.abbrev)).status_code == 404
