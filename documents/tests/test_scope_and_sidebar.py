"""Per-league access, the sport filter and the sidebar entries for Documents."""

import re

import pytest
from django.urls import reverse

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_staff,
    make_rescue_league,
)
from documents.tests.factories import DocumentFactory
from tests.world import module_world

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def build():
    tournament = TournamentFactory(is_public=True)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    return tournament, rescue, soccer


world = module_world(build)


def _url(name, tournament, **kwargs):
    return reverse(name, kwargs={"slug": tournament.slug, **kwargs})


def _abbrevs(response):
    return {row["league"].abbrev for row in response.context_data["rows"]}


def _hrefs(client, tournament):
    """The sidebar's links to the Documents area, as ``path?query``."""
    html = client.get(_url("tournament:team_list_all", tournament)).content.decode()
    links = re.findall(r'class="(?:side-item|side-tool)[^"]*" href="([^"]+)"', html)
    return {h for h in links if "/documents/" in h}


def test_a_committee_sees_and_opens_only_its_sport_and_a_user_without_caps_nothing(client, world):
    tournament, rescue, soccer = world
    client.force_login(UserFactory())
    assert _hrefs(client, tournament) == set(), "a user without caps sees no documents entries"

    client.force_login(add_staff(tournament, "rescue.committee"))
    links = _hrefs(client, tournament)
    assert links
    assert all("sport=rescue" in h for h in links)
    assert _url("documents:hub", tournament) not in links, "the committee has no tournament entry"
    page = client.get(_url("documents:hub", tournament) + "?sport=rescue")
    assert _abbrevs(page) == {"RSC"}
    assert _abbrevs(client.get(_url("documents:hub", tournament))) == {"RSC"}

    config = DocumentFactory(league=soccer, name="Safety form", requirement="optional")
    for name in ("settings", "delete", "reset", "teams", "files"):
        url = _url(f"documents:{name}", tournament, abbrev=soccer.abbrev, pk=config.pk)
        assert client.get(url).status_code in (403, 404), name
    # A rescue league's URL with a soccer document's pk is no way around it.
    crossed = _url("documents:settings", tournament, abbrev=rescue.abbrev, pk=config.pk)
    assert client.get(crossed).status_code == 404

    TeamFactory(league=rescue, name="Rescuers")
    TeamFactory(league=soccer, name="Kickers")
    data = client.get(_url("documents:import_teams", tournament)).json()
    assert {t["name"] for t in data["teams"]} == {"Rescuers"}
    assert {lg["abbrev"] for lg in data["leagues"]} == {rescue.abbrev}
