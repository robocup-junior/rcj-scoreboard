"""League dashboard / detail / create / edit / delete views.

Each test walks one scenario: it builds the world once and checks its facets in sequence.
"""

import datetime
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import TodoDismissal
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from inspection.models import LeagueInspection
from soccer.fixtures import generate_round_robin, generate_single_elim, generate_swiss_round
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db

FROZEN = datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)


def _league_url(name, league, abbrev=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": abbrev or league.abbrev}
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _soccer(**fields):
    scoring = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}
    return {"league_type": "soccer", **scoring, **fields}


def _rescue(subleague="line"):
    return {
        "name": "Rescue Line",
        "abbrev": "RL",
        "league_type": "rescue",
        "rescue_subleague": subleague,
    }


def _leagues_url(tournament):
    """Choose leagues: the list hosts reorder, edit, delete and add leagues on."""
    return reverse("tournament:league_select", kwargs={"slug": tournament.slug})


def _create_url(tournament):
    return reverse("tournament:league_create", kwargs={"slug": tournament.slug})


def _row_html(html, league):
    """The list row of ``league`` (up to the next row)."""
    return html.split(f'data-pk="{league.pk}"', 1)[1].split("data-pk=", 1)[0]


# --- the list of leagues ---------------------------------------------------


@pytest.mark.sweep
def test_choose_leagues_lists_leagues_in_order_with_their_controls(
    client_for, public_tournament, league
):
    tournament = public_tournament
    leagues_url = _leagues_url(tournament)
    host = client_for("host")
    # The list's address (and the Leagues crumb) lead to where the caller finds leagues.
    listed = reverse("tournament:league_list", kwargs={"slug": tournament.slug})
    assert host.get(listed).url == leagues_url
    assert client_for("soccer.committee").get(listed).url == reverse(
        "tournament:dashboard", kwargs={"slug": tournament.slug}
    )
    host = client_for("host")
    tournament.is_archived = True
    tournament.save()
    assert "leagues" not in host.get(listed).url  # nothing to manage: the dashboard
    tournament.is_archived = False
    tournament.save()

    TeamFactory(league=league)
    free = LeagueFactory(tournament=tournament, abbrev="SV", name="Vision", order=1000)
    for abbrev, name, order in [("Z", "Zed", 1003), ("A", "Alpha", 1001), ("M", "Mid", 1002)]:
        LeagueFactory(tournament=tournament, abbrev=abbrev, name=name, order=order)

    page = host.get(leagues_url).content.decode()
    panel = page.split('id="your-leagues"', 1)[1].split("</section>", 1)[0]
    for name in ("league_create", "league_reorder"):
        assert reverse(f"tournament:{name}", kwargs={"slug": tournament.slug}) in page, name
    assert _league_url("league_detail", league) in panel
    assert _league_url("league_edit", league) in panel
    assert _league_url("league_delete", free) in panel
    assert panel.index("Alpha") < panel.index("Mid") < panel.index("Zed")

    # Delete is off, with the reason, while a league has teams.
    busy = _row_html(page, league)
    assert re.search(r"<button[^>]*disabled[^>]*>Delete</button>", busy)
    assert "In use: 1 team." in busy
    assert _league_url("league_delete", league) not in page
    assert f'action="{_league_url("league_delete", free)}"' in _row_html(page, free)


# --- host-only pages -------------------------------------------------------


# --- create / edit ---------------------------------------------------------


def test_the_add_league_form_offers_standard_leagues_once(host_client, tournament):
    create = _create_url(tournament)
    text = host_client.get(create).content.decode()
    question = text.index("What does this league play?")
    assert question < text.index('name="name"') and question < text.index('name="abbrev"')
    assert question < text.index('value="soccer_vision"')  # "Start from" follows the answer
    # Each answer offers only its own standard leagues, shown with it, and keeps the answer when
    # "Own league (empty)" reloads the form.
    soccer = text[text.index("data-league-type-soccer-config data-pl-no-submit") :]
    soccer = soccer[: soccer.index('id="id_template_soccer_help"')]
    assert 'value="soccer_vision"' in soccer and "rescue_maze" not in soccer
    assert '<input type="hidden" name="league_type" value="soccer" form="league-template">' in (
        soccer
    )
    initial = host_client.get(f"{create}?league_type=rescue&template=")
    assert initial.context["form"]["league_type"].value() == "rescue"
    rescue_template = host_client.get(f"{create}?template=rescue_maze").context["form"].initial
    assert (rescue_template["league_type"], rescue_template["rescue_subleague"]) == (
        "rescue",
        "maze",
    )

    url = f"{create}?template=soccer_infrared"
    page = host_client.get(url)
    initial = page.context["form"].initial
    assert [initial[k] for k in ("name", "abbrev", "league_type", "table_type")] == [
        "Soccer Infrared",
        "SIR",
        "soccer",
        "2v2",
    ]
    assert '<input type="hidden" name="template" value="soccer_infrared">' in page.content.decode()
    data = _soccer(name="Infrared Cup", abbrev="SIR", table_type="2v2")
    host_client.post(url, {**data, "template": "soccer_infrared"})
    league = tournament.leagues.get()
    assert (league.name, league.abbrev, league.catalog_key, league.table_type) == (
        "Infrared Cup",
        "SIR",
        "soccer_infrared",
        "2v2",
    )
    assert LeagueInspection.objects.filter(league=league).exists()  # as ticking it did

    # Now it is in the tournament: neither it nor one that is coming soon is offered to start from.
    page = host_client.get(url)
    text = page.content.decode()
    assert 'name="template" value="soccer_infrared"' not in text
    assert 'name="template" value="onstage"' not in text
    assert 'name="template" value="soccer_vision"' in text
    assert "name" not in page.context["form"].initial
    assert 'type="hidden" name="template"' not in text  # this page saves an own league
    # A page filled in from it before it was added (another tab) is refused on save.
    response = host_client.post(
        url, {**_soccer(name="Infrared again", abbrev="SIR2"), "template": "soccer_infrared"}
    )
    assert response.status_code == 400
    assert "already in the tournament" in response.content.decode()
    assert tournament.leagues.count() == 1
    # The page it was refused on saves the host's own league and returns to ``next``.
    assert 'type="hidden" name="template"' not in response.content.decode()
    back = _leagues_url(tournament)
    response = host_client.post(f"{create}?next={back}", _soccer(name="Junior Cup", abbrev="JC"))
    assert response["Location"] == back
    own = tournament.leagues.get(abbrev="JC")
    assert own.catalog_key == ""
    assert not LeagueInspection.objects.filter(league=own).exists()


# --- delete ----------------------------------------------------------------


def test_delete_a_league(host_client, league):
    tournament = league.tournament
    back = _leagues_url(tournament)

    # With teams it is refused.
    team = TeamFactory(league=league)
    refused = host_client.post(_league_url("league_delete", league), {"confirm": "1"})
    assert refused.status_code == 200
    assert "In use: 1 team." in refused.content.decode()
    assert league.teams.filter(pk=team.pk).exists()
    assert host_client.delete(_league_url("league_delete", league)).status_code == 405

    # An empty league goes with one click.
    empty = LeagueFactory(tournament=tournament, abbrev="SV", name="Vision")
    response = host_client.post(_league_url("league_delete", empty))
    assert response["Location"] == back
    assert not tournament.leagues.filter(pk=empty.pk).exists()

    # A league with setup asks first and lists what goes. The page shows no setup yet; a stage
    # added before the click (another organizer) is asked about all the same.
    setup = LeagueFactory(tournament=tournament, abbrev="SO", name="Setup")
    url = _league_url("league_delete", setup)
    assert 'name="confirm"' not in host_client.get(url).content.decode()
    StageFactory(league=setup)
    asked = host_client.post(url, {"next": back})
    assert asked.status_code == 200
    page = asked.content.decode()
    assert "<li>1 stage</li>" in page
    assert '<input type="hidden" name="confirm" value="1">' in page
    assert tournament.leagues.filter(pk=setup.pk).exists()
    response = host_client.post(url, {"next": back, "confirm": "1"})
    assert response["Location"] == back
    assert not tournament.leagues.filter(pk=setup.pk).exists()


# --- detail ----------------------------------------------------------------


# --- detail: "Up next" panel -----------------------------------------------


# --- detail: per-stage fixture summary --------------------------------------

_GENERATORS = {
    STAGE_TYPE_ROUND_ROBIN: generate_round_robin,
    STAGE_TYPE_SINGLE_ELIM: generate_single_elim,
    STAGE_TYPE_SWISS: generate_swiss_round,
}


@pytest.fixture
def fixture_league(public_tournament, league):
    return league


# --- detail: who the to-dos are loaded for -------------------------------------


def test_the_league_page_loads_to_dos_only_for_people_with_a_role(client_for, fixture_league):
    """Slow: four viewers each open a league page, which renders the whole sidebar."""

    rescue = LeagueFactory(tournament=fixture_league.tournament, abbrev="RL", league_type="rescue")
    for role, league, loads in (
        ("anon", fixture_league, False),
        ("anon", rescue, False),
        ("viewer", fixture_league, False),  # signed in, without a role
        ("soccer.inspector", fixture_league, True),
    ):
        client = client_for(role)
        with CaptureQueriesContext(connection) as queries:
            response = client.get(_league_url("league_detail", league))
        # Every load reads the dismissed to-dos.
        read = any(TodoDismissal._meta.db_table in query["sql"] for query in queries)
        shown = response.context["todo_panel"] is not None
        assert (read, shown) == (loads, loads), (role, league.abbrev)


# --- detail: multi-round Swiss (#372) ----------------------------------------


def _steps(response):
    return {
        s.name: (s.next_step.step, s.next_step.title) if s.next_step else None
        for s in response.context["stages"]
    }


def test_source_without_results_offers_no_advance_step_and_says_why(client_for, fixture_league):
    groups = StageFactory(league=fixture_league, name="Groups", order=1)
    for _ in range(4):
        StageEntryFactory(stage=groups)
    finals = StageFactory(
        league=fixture_league, name="Finals", order=2, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=groups)
    response = client_for("host").get(_league_url("league_detail", fixture_league))
    assert _steps(response) == {"Groups": None, "Finals": None}
    assert 'data-advance-reason="source_no_results"' in response.content.decode()
