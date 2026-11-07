"""Task 7: per-league access, the sport filter and the sidebar entries for Documents,
Cabinet and Surveys."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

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
from documents.models import Survey
from documents.scope import leagues_for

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
    return {
        row["league"].abbrev
        for row in response.context_data["rows"]
        if isinstance(row["league"], League)
    }


def _hrefs(client, tournament):
    """The sidebar's links to the three shared areas, as ``path?query``."""
    html = client.get(_url("tournament:team_list_all", tournament)).content.decode()
    links = re.findall(r'class="(?:side-item|side-tool)[^"]*" href="([^"]+)"', html)
    return {h for h in links if re.search(r"/(documents|cabinet|surveys)/", h)}


def test_host_sidebar_has_tournament_documents_and_cabinet(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    links = _hrefs(client, tournament)
    assert _url("documents:hub", tournament) in links
    assert _url("cabinet:browse", tournament) in links
    assert _url("cabinet:browse", tournament) + "?sport=soccer" in links
    assert _url("cabinet:browse", tournament) + "?sport=rescue" in links


def test_committee_sidebar_has_no_tournament_entries(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_staff(tournament, "rescue.committee"))
    links = _hrefs(client, tournament)
    assert _url("documents:hub", tournament) not in links
    assert _url("cabinet:browse", tournament) not in links


def test_rescue_committee_sees_only_rescue_entries_and_leagues(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_staff(tournament, "rescue.committee"))
    links = _hrefs(client, tournament)
    assert links
    assert all("sport=rescue" in h for h in links)
    assert any("/surveys/" in h for h in links)
    page = client.get(_url("documents:hub", tournament) + "?sport=rescue")
    assert _abbrevs(page) == {"RSC"}
    assert client.get(_url("documents:hub", tournament)).status_code == 200


def test_soccer_committee_gets_403_on_rescue_cabinet_league(client, world):
    tournament, rescue, _soccer = world
    team = TeamFactory(league=rescue, name="Rescuers")
    client.force_login(add_staff(tournament, "soccer.committee"))
    assert client.get(_url("cabinet:league", tournament, abbrev="RSC")).status_code == 403
    assert client.get(_url("cabinet:team", tournament, team_pk=team.pk)).status_code == 403
    page = client.get(_url("cabinet:browse", tournament))
    assert {lg.abbrev for lg in page.context_data["leagues"]} == {"SOC"}
    assert "Rescuers" not in page.content.decode()


def test_sport_filter_limits_hub_to_sport(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    soccer_page = client.get(_url("documents:hub", tournament) + "?sport=soccer")
    assert _abbrevs(soccer_page) == {"SOC"}
    rescue_page = client.get(_url("documents:hub", tournament) + "?sport=rescue")
    assert _abbrevs(rescue_page) == {"RSC"}


def test_sport_filter_limits_cabinet_and_surveys(client, world):
    tournament, rescue, _soccer = world
    survey = Survey.objects.create(
        tournament=tournament, name="Rescue only", opens_at=timezone.now(), deadline=timezone.now()
    )
    survey.leagues.add(rescue)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    both = client.get(_url("cabinet:browse", tournament))
    assert {lg.abbrev for lg in both.context_data["leagues"]} == {"RSC", "SOC"}
    assert "Rescue only" in client.get(_url("surveys:list", tournament)).content.decode()
    page = client.get(_url("surveys:list", tournament) + "?sport=soccer").content.decode()
    assert "Rescue only" not in page
    page = client.get(_url("surveys:list", tournament) + "?sport=rescue").content.decode()
    assert "Rescue only" in page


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
    assert resolve_section("cabinet:browse").key == "cabinet"
    assert resolve_section("cabinet:browse", "soccer").key == "soccer"
    assert resolve_section("documents:hub", "rescue").key == "rescue"
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    for url, key in [
        (_url("cabinet:browse", tournament), "cabinet"),
        (_url("cabinet:browse", tournament) + "?sport=soccer", "soccer"),
        (_url("cabinet:league", tournament, abbrev="RSC"), "rescue"),
        (_url("documents:hub", tournament), "documents"),
    ]:
        assert client.get(url).context["nav_section_key"] == key


def test_only_the_filtered_sports_tool_is_highlighted(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    for url in (
        _url("cabinet:browse", tournament),
        _url("cabinet:browse", tournament) + "?sport=soccer",
    ):
        groups = client.get(url).context["nav_sports"]
        active = {g.sport.key for g in groups for t in g.tools if t.active}
        assert active == (set() if "sport=" not in url else {"soccer"})


def test_a_rescue_committee_cannot_move_a_document_to_soccer_scopes(client, world):
    from documents.models import Document
    from documents.tests.factories import DocumentFactory

    tournament, rescue, soccer = world
    config = DocumentFactory(league=rescue, name="Safety form", requirement="optional")
    config.scoring = {"unscored": True}
    config.save()
    client.force_login(add_staff(tournament, "rescue.committee"))
    url = _url("documents:settings", tournament, abbrev=rescue.abbrev, pk=config.pk)
    page = client.get(url)
    assert page.status_code == 200
    offered = {value for value, _ in page.context["form"].fields["scope"].choices}
    assert offered == {f"league:{rescue.pk}"}
    for scope in ("everyone", "soccer", f"league:{soccer.pk}"):
        data = {
            f: ("" if v is None else v)
            for f, v in page.context["form"].initial.items()
            if v is not None
        }
        data.update(
            requirement="optional", hand_in="form", formats="", late_policy="closed",
            late_penalty_percent="0", blocks_json="[]", blocks_editor="json", scope=scope,
        )  # fmt: skip
        client.post(url, data)
        config.refresh_from_db()
        assert (config.league_id, config.sport) == (rescue.pk, ""), scope
    assert Document.objects.filter(pk=config.pk, league=rescue).exists()


def test_the_import_endpoint_lists_only_the_callers_leagues(client, world):
    from core.tests.factories import TeamFactory

    tournament, rescue, soccer = world
    TeamFactory(league=rescue, name="Rescuers")
    TeamFactory(league=soccer, name="Kickers")
    client.force_login(add_staff(tournament, "rescue.committee"))
    data = client.get(_url("documents:import_teams", tournament)).json()
    assert {t["name"] for t in data["teams"]} == {"Rescuers"}
    assert {lg["abbrev"] for lg in data["leagues"]} == {rescue.abbrev}
