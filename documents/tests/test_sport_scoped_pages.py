"""Inside ``?sport=`` the Templates tab shows what that sport can use, a new template is filed
under it, collapsible cards remember their state client-side, and no saved filter ever shows up
on another tab, another sport's page or the all-sports page."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.models import DocumentType
from tests.world import module_world

pytestmark = pytest.mark.django_db

SAVED = "Showing your saved filter"


def _url(name, tournament, **query):
    url = reverse(name, kwargs={"slug": tournament.slug})
    return url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def build():
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament, abbrev="SIR", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    return tournament, soccer, rescue


world = module_world(build)


@pytest.fixture
def tournament(world):
    return world[0]


@pytest.fixture
def soccer(world):
    return world[1]


@pytest.fixture
def rescue(world):
    return world[2]


def _make(tournament, name, audience=""):
    return DocumentType.objects.create(tournament=tournament, name=name, audience=audience)


# --- Templates tab -------------------------------------------------------------------------------


def test_templates_in_a_sport_list_only_that_sport_and_everyone(
    client, tournament, host, soccer, rescue
):
    for name, audience in (("Soc", "soccer"), ("Res", "rescue"), ("All", "")):
        _make(tournament, name + " mine", audience)
        DocumentType.objects.create(tournament=None, name=name + " lib", audience=audience)
    url = _url("documents:tournament_types", tournament)

    page = client.get(url, {"sport": "soccer"})
    assert {r["type"].name for r in page.context["types"]} == {"Soc mine", "All mine"}
    assert {r["row"].name for r in page.context["library"]["rows"]} == {"Soc lib", "All lib"}
    assert [label for label, _ in page.context["league_groups"]] == ["Soccer"]

    assert len(client.get(url).context["types"]) == 3


def test_a_new_template_in_a_sport_defaults_to_it_and_can_be_changed(
    client, tournament, host, soccer, rescue
):
    url = _url("documents:tournament_types", tournament)
    page = client.get(url, {"sport": "soccer"})
    assert page.context["new_for"] == "soccer"
    assert client.get(url).context["new_for"] == ""

    client.post(url + "?sport=soccer", {"name": "A", "audience": "soccer"})
    client.post(url + "?sport=soccer", {"name": "B", "audience": "rescue"})
    assert DocumentType.objects.get(name="A").audience == "soccer"
    assert DocumentType.objects.get(name="B").audience == "rescue"

    html = client.get(_url("documents:hub", tournament)).content.decode()
    assert f'data-remember-key="league-{soccer.pk}"' in html, "hub cards remember their state"
    assert "page_behaviours.js" in html


# --- Saved filters never leak --------------------------------------------------------------------


@pytest.mark.sweep
def test_a_documents_filter_stays_on_its_tab_and_sport(client, tournament, host, soccer, rescue):
    url = _url("documents:tournament_types", tournament)
    assert client.get(url, {"sport": "soccer", "q": "x"}).status_code == 200
    assert SAVED in client.get(url, {"sport": "soccer"}).content.decode()
    assert SAVED not in client.get(url, {"sport": "rescue"}).content.decode()
    assert SAVED not in client.get(url).content.decode()
    # A filter saved on one tab shows on no other tab.
    for other in ("documents:submissions", "documents:reviewers"):
        page = client.get(_url(other, tournament), {"sport": "soccer"})
        assert SAVED not in page.content.decode(), other
