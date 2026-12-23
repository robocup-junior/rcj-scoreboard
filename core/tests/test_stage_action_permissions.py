"""Access matrix shared by the host stage actions (fixtures, Swiss, auto-place, advance, seed)."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory
from tests.helpers import assert_access

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

GET_URLS = [
    "tournament:stage_plan_fixtures_confirm",
    "tournament:stage_generate_fixtures_confirm",
    "tournament:stage_next_round_confirm",
    "tournament:stage_next_round",
    "tournament:stage_autoplace_confirm",
    "soccer:advance_preview",
    "soccer:advance_report",
    "soccer:advance_placement",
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


ALL_ACTIONS = GET_URLS + POST_ONLY_URLS + REDIRECT_URLS


def _under_another_league_is_404(host_client, stage, names):
    other = LeagueFactory(tournament=stage.league.tournament, abbrev="VIS")
    for name in names:
        method = host_client.post if name in POST_ONLY_URLS else host_client.get
        assert method(_url(name, stage, abbrev=other.abbrev)).status_code == 404, name


def test_stage_action_views_reject_the_wrong_method_and_a_stage_under_another_league(
    client_for, host_client, stage
):
    """Default run: the first view of each kind (the guard is in each view's own lookup);
    ``test_every_stage_action_view_rejects_a_stage_under_another_league`` runs them all."""
    assert_access(client_for, _url(POST_ONLY_URLS[0], stage), host=405)
    assert_access(client_for, _url(GET_URLS[0], stage), method="put", host=405)
    _under_another_league_is_404(
        host_client, stage, [GET_URLS[0], POST_ONLY_URLS[0], REDIRECT_URLS[0]]
    )


@pytest.mark.sweep
def test_every_stage_action_view_rejects_a_stage_under_another_league(host_client, stage):
    _under_another_league_is_404(host_client, stage, ALL_ACTIONS)
    for name in POST_ONLY_URLS[1:]:
        assert host_client.get(_url(name, stage)).status_code == 405, name
    for name in GET_URLS[2:4]:
        assert host_client.put(_url(name, stage)).status_code == 405, name
