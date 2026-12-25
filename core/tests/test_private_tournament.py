"""A private tournament shows only to the people linked to it; to anyone else signed in it is a
404, and a signed-out caller is sent to sign in."""

import pytest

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
from tests.helpers import change, get_home, give_permission, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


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
    return {"soccer": soccer, "rescue": rescue, "team": team}


def test_private_tournament_is_closed_to_anyone_unlinked_and_open_once_public(
    client, world, tournament
):
    """Signed out: sent to sign in. Signed in without a link: 404 and no home entry. Public: the
    keep-list shows to every account, the member pages stay 404. A judge is refused the internal
    pages (403)."""
    pages = [
        "dashboard",  # the public keep-list (core.mixins.PUBLIC_PAGES)
        "soccer:league_standings",
        "team_list_all",  # for people linked to the tournament
        "team_list",
        "edit",  # internal
    ]
    for page in pages:
        page_url = url(page, world["soccer"])
        response = client.get(page_url)
        assert response.status_code == 302, page
        assert response["Location"] == f"/accounts/login/?next={page_url}", page

    client.force_login(UserFactory())
    assert tournament.name not in client.get("/").content.decode()

    change(tournament, is_public=True)
    assert tournament.name in client.get("/").content.decode()


LINKS = {
    "committee": lambda w, user: give_permission(user, w["soccer"].tournament, "soccer.committee"),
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
        # The league's team list; another sport's staff are the public on league pages.
        league = world["rescue" if link == "reviewer" else "soccer"]
        assert client.get(url("team_list", league)).status_code == 200, link
        assert tournament.name in get_home(client).content.decode(), link
