"""A private tournament shows only to the people linked to it; to anyone else signed in it is a
404, and a signed-out caller is sent to sign in."""

import pytest
from django.urls import reverse

from core.models import League, TeamContact
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from documents.tests.factories import ReviewerFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import get_home, give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(tournament):
    soccer = LeagueFactory(
        tournament=tournament, abbrev="SO", name="Soccer Open", league_type=League.Type.SOCCER
    )
    rescue = LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type=League.Type.RESCUE
    )
    team = TeamFactory(league=soccer)
    StageFactory(league=soccer)
    return {"slug": tournament.slug, "soccer": soccer, "rescue": rescue, "team": team}


def _keep_list_urls(world):
    """Pages of the public keep-list (core.mixins.PUBLIC_PAGES)."""
    scope = {"slug": world["slug"]}
    league = {**scope, "abbrev": world["soccer"].abbrev}
    return [
        reverse("tournament:dashboard", kwargs=scope),
        reverse("soccer:league_standings", kwargs=league),
    ]


def _member_urls(world, sport="soccer"):
    """Read pages for people linked to the tournament: the public gets a 404 even on a public one.
    The league page is of ``sport``: another sport's staff are the public on league pages."""
    scope = {"slug": world["slug"]}
    league = {**scope, "abbrev": world[sport].abbrev}
    return [
        reverse("tournament:team_list_all", kwargs=scope),
        reverse("tournament:team_list", kwargs=league),
    ]


def _internal_urls(world):
    scope = {"slug": world["slug"]}
    return [
        reverse("tournament:edit", kwargs=scope),
        reverse("tournament:people", kwargs=scope),
    ]


def test_private_tournament_is_closed_to_anyone_unlinked_and_open_once_public(
    client, world, tournament
):
    """Signed out: sent to sign in. Signed in without a link: 404 and no home entry. Public: the
    keep-list shows to every account, the member pages stay 404. A judge is refused the internal
    pages (403)."""
    urls = [*_keep_list_urls(world), *_member_urls(world), *_internal_urls(world)]
    for url in urls:
        response = client.get(url)
        assert response.status_code == 302, url
        assert response["Location"] == f"/accounts/login/?next={url}", url

    client.force_login(UserFactory())
    for url in urls:
        assert client.get(url).status_code == 404, url
    assert tournament.name not in client.get("/").content.decode()

    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    for url in _keep_list_urls(world):
        assert client.get(url).status_code == 200, url
    for url in _member_urls(world):
        assert client.get(url).status_code == 404, url
    assert tournament.name in client.get("/").content.decode()
    tournament.is_public = False
    tournament.save(update_fields=["is_public"])

    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    client.force_login(judge)
    for url in _internal_urls(world):
        assert client.get(url).status_code == 403, url


LINKS = {
    "committee": lambda w, user: give_permission(user, w["soccer"].tournament, "soccer.committee"),
    "judge": lambda w, user: give_permission(user, w["soccer"].tournament, "rescue.judge"),
    "reviewer": lambda w, user: ReviewerFactory(user=user, league=w["rescue"]),
    "referee": lambda w, user: RefereeFactory(tournament=w["soccer"].tournament, person__user=user),
    "team contact": lambda w, user: TeamContact.objects.create(
        team=w["team"], email=user.email, kind="mentor"
    ),
    "volunteer": lambda w, user: PersonFactory(tournament=w["soccer"].tournament, user=user),
    "pending request": lambda w, user: PersonFactory(
        tournament=w["soccer"].tournament, user=user, status="applied"
    ),
}


def test_every_kind_of_link_sees_the_private_tournament(client, world, tournament):
    for link, attach in LINKS.items():
        user = UserFactory()
        attach(world, user)
        client.force_login(user)
        sport = "rescue" if link in {"judge", "reviewer"} else "soccer"
        for url in _member_urls(world, sport)[1:]:  # the league's team list (its sport's staff)
            assert client.get(url).status_code == 200, (link, url)
        assert tournament.name in get_home(client).content.decode(), link
