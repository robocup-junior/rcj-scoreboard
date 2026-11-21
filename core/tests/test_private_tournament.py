"""A private tournament is "login required": any signed-in account sees its public pages."""

import pytest
from django.urls import reverse

from core.models import League
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(tournament):
    soccer = LeagueFactory(
        tournament=tournament, abbrev="SO", name="Soccer Open", league_type=League.Type.SOCCER
    )
    rescue = LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type=League.Type.RESCUE
    )
    TeamFactory(league=soccer)
    StageFactory(league=soccer)
    return {"slug": tournament.slug, "soccer": soccer, "rescue": rescue}


def _public_urls(world):
    scope = {"slug": world["slug"]}
    league = {**scope, "abbrev": world["soccer"].abbrev}
    return [
        reverse("tournament:dashboard", kwargs=scope),
        reverse("tournament:league_list", kwargs=scope),
        reverse("tournament:league_detail", kwargs=league),
        reverse("tournament:team_list_all", kwargs=scope),
        reverse("tournament:team_list", kwargs=league),
        reverse("tournament:referee_list", kwargs=scope),
        reverse("soccer:league_standings", kwargs=league),
        reverse("rescue:landing", kwargs=scope),
    ]


def _internal_urls(world):
    scope = {"slug": world["slug"]}
    return [
        reverse("rescue:rounds", kwargs=scope),
        reverse("tournament:edit", kwargs=scope),
        reverse("tournament:people_accounts", kwargs=scope),
        reverse("tournament:activity", kwargs=scope),
        reverse("tournament:referee_import", kwargs=scope),
    ]


def test_anonymous_gets_not_found_everywhere(client, world):
    for url in [*_public_urls(world), *_internal_urls(world)]:
        assert client.get(url).status_code == 404, url


def test_signed_in_account_without_a_role_sees_every_public_page(client, world, tournament):
    client.force_login(UserFactory())

    for url in _public_urls(world):
        assert client.get(url).status_code == 200, url
    assert tournament.name in client.get("/").content.decode()


def test_signed_in_account_without_a_role_is_refused_the_internal_pages(client, world):
    client.force_login(UserFactory())

    for url in _internal_urls(world):
        assert client.get(url).status_code == 403, url


def test_judge_keeps_the_public_pages_of_a_private_tournament(client, world, tournament):
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    client.force_login(judge)

    for url in _public_urls(world):
        assert client.get(url).status_code == 200, url
    for url in _internal_urls(world):
        assert client.get(url).status_code == 403, url
