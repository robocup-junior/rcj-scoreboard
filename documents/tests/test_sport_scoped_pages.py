"""Inside ``?sport=`` the Templates tab shows what that sport can use, a new template is filed
under it, collapsible cards remember their state client-side, and no saved filter ever shows up
on another tab, another sport's page or the all-sports page."""

import pytest
from django.test import Client
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.models import DocumentType
from documents.tests.factories import login_host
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
    assert {r["type"].name for r in page.context["library"]} == {"Soc lib", "All lib"}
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
    assert "cards_remember.js" in html


# --- Saved filters never leak --------------------------------------------------------------------

TABS = [
    ("documents:submissions", {"q": "x"}),
    ("documents:submissions", {"r_q": "x"}),
    ("documents:reviewers", {"league": "{soccer}"}),
    ("documents:answers", {"q": "x"}),
    ("documents:tournament_types", {"q": "x"}),
]


def _fresh(tournament):
    """A client of a new host, who has no saved filters yet (they are kept per user)."""
    fresh = Client()
    login_host(fresh, tournament)
    return fresh


def test_a_documents_filter_stays_on_its_tab_and_sport(client, tournament, host, soccer, rescue):
    for name, params in TABS:
        fresh = _fresh(tournament)
        params = {k: v.format(soccer=soccer.pk) for k, v in params.items()}
        url = _url(name, tournament)
        assert fresh.get(url, {"sport": "soccer", **params}).status_code == 200
        assert SAVED in fresh.get(url, {"sport": "soccer"}).content.decode(), name
        if name == "documents:tournament_types":
            assert SAVED not in fresh.get(url, {"sport": "rescue"}).content.decode(), name
            assert SAVED not in fresh.get(url).content.decode(), name

    # A filter saved on one tab shows on no other tab.
    url = _url("documents:submissions", tournament)
    client.get(url, {"sport": "soccer", "q": "x"})
    for other in {n for n, _ in TABS} - {"documents:submissions"}:
        page = client.get(_url(other, tournament), {"sport": "soccer"})
        assert SAVED not in page.content.decode(), other

    fresh = _fresh(tournament)
    fresh.get(url, {"sport": "soccer", "r_q": "x"})
    html = fresh.get(url, {"sport": "soccer"}).content.decode()
    assert html.count(SAVED) == 1  # the reviewers bar only; the hand-ins bar saved nothing
