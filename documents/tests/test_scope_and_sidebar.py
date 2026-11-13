"""Per-league access, the sport filter and the sidebar entries for Documents."""

import re

import pytest
from django.urls import reverse

from core.models import League, TournamentMembership
from core.nav_sections import resolve_section
from core.roles import Cap
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_member,
    add_staff,
    make_rescue_league,
)
from documents.scope import leagues_for
from documents.tests.factories import DocumentFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory(is_public=True)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    return tournament, rescue, soccer


def _url(name, tournament, **kwargs):
    return reverse(name, kwargs={"slug": tournament.slug, **kwargs})


def _abbrevs(response):
    return {row["league"].abbrev for row in response.context_data["rows"]}


def _hrefs(client, tournament):
    """The sidebar's links to the Documents area, as ``path?query``."""
    html = client.get(_url("tournament:team_list_all", tournament)).content.decode()
    links = re.findall(r'class="(?:side-item|side-tool)[^"]*" href="([^"]+)"', html)
    return {h for h in links if "/documents/" in h}


def test_host_sidebar_has_tournament_documents_and_each_sports_entry(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    links = _hrefs(client, tournament)
    assert _url("documents:hub", tournament) in links
    assert _url("documents:hub", tournament) + "?sport=soccer" in links
    assert _url("documents:hub", tournament) + "?sport=rescue" in links


def test_committee_sidebar_has_no_tournament_entry(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_staff(tournament, "rescue.committee"))
    assert _url("documents:hub", tournament) not in _hrefs(client, tournament)


def test_rescue_committee_sees_only_rescue_entries_and_leagues(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_staff(tournament, "rescue.committee"))
    links = _hrefs(client, tournament)
    assert links
    assert all("sport=rescue" in h for h in links)
    page = client.get(_url("documents:hub", tournament) + "?sport=rescue")
    assert _abbrevs(page) == {"RSC"}
    assert _abbrevs(client.get(_url("documents:hub", tournament))) == {"RSC"}


def test_sport_filter_limits_hub_to_sport(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    soccer_page = client.get(_url("documents:hub", tournament) + "?sport=soccer")
    assert _abbrevs(soccer_page) == {"SOC"}
    rescue_page = client.get(_url("documents:hub", tournament) + "?sport=rescue")
    assert _abbrevs(rescue_page) == {"RSC"}


def test_user_without_caps_sees_no_documents_entries(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(UserFactory())
    assert _hrefs(client, tournament) == set()


def test_leagues_for(world):
    tournament, rescue, soccer = world
    host = add_member(tournament, TournamentMembership.Role.HOST)
    committee = add_staff(tournament, "soccer.committee")
    assert set(leagues_for(host, tournament, Cap.DOCS_CONFIGURE)) == {rescue, soccer}
    assert set(leagues_for(host, tournament, Cap.DOCS_CONFIGURE, "rescue")) == {rescue}
    assert set(leagues_for(committee, tournament, Cap.DOCS_CONFIGURE)) == {soccer}
    assert not leagues_for(committee, tournament, Cap.DOCS_CONFIGURE, "rescue")


def test_sections_follow_the_sport(client, world):
    tournament, _rescue, _soccer = world
    assert resolve_section("documents:hub").key == "documents"
    assert resolve_section("documents:hub", "rescue").key == "rescue"
    assert resolve_section("documents:hub", "onstage").key == "documents"
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    for url, key in [
        (_url("documents:hub", tournament), "documents"),
        (_url("documents:hub", tournament) + "?sport=soccer", "soccer"),
        (_url("documents:tournament_types", tournament) + "?sport=rescue", "rescue"),
    ]:
        assert client.get(url).context["nav_section_key"] == key


def test_only_the_filtered_sports_tool_is_highlighted(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    for url in (
        _url("documents:hub", tournament),
        _url("documents:hub", tournament) + "?sport=soccer",
    ):
        groups = client.get(url).context["nav_sports"]
        active = {g.sport.key for g in groups for t in g.tools if t.active}
        assert active == (set() if "sport=" not in url else {"soccer"})


def test_the_trail_of_a_documents_page_ends_at_documents_with_its_sport(client, world):
    tournament, rescue, _soccer = world
    config = DocumentFactory(league=rescue, name="Safety form")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    page = client.get(_url("documents:settings", tournament, abbrev=rescue.abbrev, pk=config.pk))
    assert [c.label for c in page.context["nav_crumbs"]] == ["Rescue", "Documents"]
    tab = client.get(_url("documents:tournament_types", tournament) + "?sport=rescue")
    assert [(c.label, c.url) for c in tab.context["nav_crumbs"]][-1] == ("Documents", None)


def test_a_committee_cannot_open_another_sports_document(client, world):
    tournament, rescue, soccer = world
    config = DocumentFactory(league=soccer, name="Safety form", requirement="optional")
    client.force_login(add_staff(tournament, "rescue.committee"))
    for name in ("settings", "delete", "reset", "teams", "files"):
        url = _url(f"documents:{name}", tournament, abbrev=soccer.abbrev, pk=config.pk)
        assert client.get(url).status_code in (403, 404), name
    # A rescue league's URL with a soccer document's pk is no way around it.
    crossed = _url("documents:settings", tournament, abbrev=rescue.abbrev, pk=config.pk)
    assert client.get(crossed).status_code == 404


def test_the_import_endpoint_lists_only_the_callers_leagues(client, world):
    tournament, rescue, soccer = world
    TeamFactory(league=rescue, name="Rescuers")
    TeamFactory(league=soccer, name="Kickers")
    client.force_login(add_staff(tournament, "rescue.committee"))
    data = client.get(_url("documents:import_teams", tournament)).json()
    assert {t["name"] for t in data["teams"]} == {"Rescuers"}
    assert {lg["abbrev"] for lg in data["leagues"]} == {rescue.abbrev}
