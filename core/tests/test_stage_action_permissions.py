"""Access matrix shared by the host stage actions (fixtures, Swiss, auto-place, advance, seed, next stage)."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory
from tests.helpers import assert_access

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
POST_URLS = [
    "tournament:stage_plan_fixtures_confirm",
    "tournament:stage_generate_fixtures_confirm",
    "tournament:stage_next_round",
    "tournament:stage_autoplace_confirm",
    "soccer:advance_confirm",
    "soccer:advance_teams",
    "soccer:advance_seeding",
    "soccer:advance_generate",
    "tournament:entry_populate_from_source",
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


@pytest.mark.parametrize("name", GET_URLS)
def test_get_is_host_only_and_anonymous_signs_in_on_private(client_for, stage, name):
    assert_access(
        client_for,
        _url(name, stage),
        host=200,
        region_admin=200,
        superuser=200,
        referee=403,
        viewer=404,
        anon="login",
    )


@pytest.mark.parametrize("name", GET_URLS)
def test_get_on_public_tournament(client_for, public_tournament, stage, name):
    assert_access(client_for, _url(name, stage), host=200, referee=403, viewer=403, anon="login")


@pytest.mark.parametrize("name", REDIRECT_URLS)
def test_redirect_is_host_only_and_anonymous_signs_in_on_private(client_for, stage, name):
    assert_access(
        client_for,
        _url(name, stage),
        host=302,
        region_admin=302,
        superuser=302,
        referee=403,
        viewer=404,
        anon="login",
    )


@pytest.mark.parametrize("name", POST_URLS)
def test_post_denied_to_non_hosts(client_for, stage, name):
    url = _url(name, stage)
    assert_access(client_for, url, method="post", referee=403, viewer=404, anon="login")


@pytest.mark.parametrize("name", POST_URLS)
def test_post_on_public_tournament(client_for, public_tournament, stage, name):
    url = _url(name, stage)
    assert_access(client_for, url, method="post", referee=403, viewer=403, anon="login")


@pytest.mark.parametrize("name", POST_ONLY_URLS)
def test_post_only_views_reject_get(client_for, stage, name):
    assert_access(client_for, _url(name, stage), host=405)


@pytest.mark.parametrize("name", GET_URLS[:1] + GET_URLS[2:4])
def test_confirm_views_reject_put(client_for, stage, name):
    assert_access(client_for, _url(name, stage), method="put", host=405)


@pytest.mark.parametrize("name", GET_URLS + POST_ONLY_URLS + REDIRECT_URLS)
def test_stage_under_another_league_404s(host_client, stage, name):
    other = LeagueFactory(tournament=stage.league.tournament, abbrev="VIS")
    method = host_client.post if name in POST_ONLY_URLS else host_client.get
    assert method(_url(name, stage, abbrev=other.abbrev)).status_code == 404
