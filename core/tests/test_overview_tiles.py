"""The squares of the sport and league overviews (``core.sports`` tools): who sees which, where
each league square lands, and the league actions around them."""

import html
import re

import pytest
from django.test import Client
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from documents.tests.factories import DocumentFactory
from inspection.tests.factories import LeagueInspectionFactory
from tests.helpers import make_caller, pick_rows
from tests.world import module_world

pytestmark = pytest.mark.django_db

_SQUARE = re.compile(
    r'<a class="card-link" href="([^"]+)">\s*<div class="card-link-icon">[^<]*</div>\s*'
    r'<div class="card-link-title">([^<]+)</div>'
)


def _squares(response) -> dict[str, str]:
    """``{title: url}`` of the page's squares."""
    assert response.status_code == 200
    return {
        html.unescape(title): html.unescape(url)
        for url, title in _SQUARE.findall(response.content.decode())
    }


def _client(kind, tournament):
    client = Client()
    user = make_caller(kind, tournament)
    if user is not None and user.is_authenticated:
        client.force_login(user)
    return client


def _build_soccer():
    """A soccer tournament: league A set up (inspection, a document), league B bare."""
    tournament = TournamentFactory(is_public=True)
    a = LeagueFactory(tournament=tournament, name="Alpha League", abbrev="AAQ")
    b = LeagueFactory(tournament=tournament, name="Beta League", abbrev="BBQ")
    LeagueInspectionFactory(league=a)
    DocumentFactory(league=a)
    return tournament, a, b


soccer = module_world(_build_soccer)


def _detail(league):
    return reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _sport(tournament):
    return reverse("soccer:landing", kwargs={"slug": tournament.slug})


LEAGUE_SQUARES = {
    "Teams",
    "Schedule",
    "Standings",
    "Fields & rooms",
    "Ranking",
    "Inspection",
    "Documents",
    "Cabinet",
}
SPORT_SQUARES = {
    "Teams",
    "Enter results",
    "Schedule",
    "Fields & rooms",
    "Referees",
    "Modules",
    "Ranking",
    "Inspection",
    "Interviews",
    "Documents",
    "Cabinet",
    "People",
}


@pytest.mark.sweep
def test_squares_by_caller(soccer):
    """One world, four callers: who sees which squares, the delete link, and the setup-gated squares."""
    tournament, a, b = soccer
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RRQ")
    TeamFactory(league=a, name="Soccer Squad")
    TeamFactory(league=rescue, name="Rescue Squad")
    delete = reverse("tournament:league_delete", kwargs={"slug": tournament.slug, "abbrev": "AAQ"})
    for kind, league_squares, sport_squares, sees_delete in [
        ("host", LEAGUE_SQUARES, SPORT_SQUARES, True),
        ("soccer.committee", LEAGUE_SQUARES, SPORT_SQUARES, False),
        # The public: no Teams page (staff only); the league page keeps its public panels.
        ("anon", set(), {"Schedule"}, False),
    ]:
        client = _client(kind, tournament)
        sport_page = client.get(_sport(tournament))
        assert set(_squares(sport_page)) == sport_squares, kind
        if kind == "host":
            sport_squares_of_host = _squares(sport_page)
        league_page = client.get(_detail(a))
        assert set(_squares(league_page)) == league_squares, kind
        # Delete sits on the sport overview for league managers, never on the league page.
        assert (delete in sport_page.content.decode()) is sees_delete, kind
        assert delete not in league_page.content.decode(), kind

    client = _client("soccer.inspector", tournament)
    squares = _squares(client.get(_detail(a)))
    assert set(squares) == {"Inspection"}
    assert client.get(squares["Inspection"]).status_code == 200

    client = _client("host", tournament)
    # The sport's Teams square lists only that sport's teams (the host's sport page, loaded above).
    body = client.get(sport_squares_of_host["Teams"]).content.decode()
    assert "Soccer Squad" in body
    assert "Rescue Squad" not in body
    # Inspection and Documents squares wait for their setup (and an active inspection point).
    assert {"Inspection", "Documents"}.isdisjoint(_squares(client.get(_detail(b))))
    LeagueInspectionFactory(league=b)
    DocumentFactory(league=b)
    assert {"Inspection", "Documents"} <= set(_squares(client.get(_detail(b))))
    league = LeagueFactory(tournament=tournament, abbrev="CCQ")
    LeagueInspectionFactory(league=league, mode=None)  # set up, but the hub offers no point
    assert "Inspection" not in _squares(client.get(_detail(league)))


def _delete_link(page, url_name, **kwargs) -> str:
    path = re.escape(reverse(f"tournament:{url_name}", kwargs=kwargs))
    return html.unescape(re.search(rf'href="({path}[^"]*)">Delete<', page).group(1))


@pytest.mark.sweep
def test_edit_and_delete_from_an_overview_return_to_it(soccer):
    """Walks the editors and deletes of one world: each return target needs its own request."""
    tournament, a, _b = soccer
    client = _client("host", tournament)

    # Delete sits at the end of the team editor and returns to the Teams page.
    team = TeamFactory(league=a)
    teams = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    team_edit = reverse(
        "tournament:team_edit", kwargs={"slug": tournament.slug, "abbrev": "AAQ", "pk": team.pk}
    )
    delete = _delete_link(
        client.get(team_edit).content.decode(),
        "team_delete",
        slug=tournament.slug,
        abbrev="AAQ",
        pk=team.pk,
    )
    assert client.post(delete).url == teams
    assert not a.teams.exists()

    overview = _sport(tournament)
    delete = _delete_link(
        client.get(overview).content.decode(), "league_delete", slug=tournament.slug, abbrev="BBQ"
    )
    cancel = re.search(r'href="([^"]+)">Cancel<', client.get(delete).content.decode()).group(1)
    assert html.unescape(cancel) == overview
    assert client.post(delete, {"confirm": "1"}).url == overview
    assert not tournament.leagues.filter(abbrev="BBQ").exists()

    # Save returns to ?next= unless the league's code changed, then to the new league page.
    league_edit = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": "AAQ"}
    )
    scoring = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}
    for abbrev in ("AAQ", "AZQ"):
        data = {"name": "Alpha", "abbrev": abbrev, "league_type": "soccer", **scoring}
        response = client.post(f"{league_edit}?next={overview}", data)
        a.refresh_from_db()
        assert response.url == (overview if abbrev == "AAQ" else _detail(a)), abbrev


def _rescue_tournament():
    tournament = TournamentFactory()
    league = LeagueFactory(
        tournament=tournament,
        league_type="rescue",
        abbrev="RLQ",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    return tournament, league


def _league_types(form_html) -> list[str]:
    return [value for value, _label, _checked in pick_rows(form_html, "league_type") if value]


def _stage_pick(client, league) -> tuple[str, dict]:
    """The action and fields of the league page's one-click add-stage pick."""
    page = client.get(_detail(league)).content.decode()
    menu = re.search(
        r'<details class="row-disclosure" id="rescue-stage-add">.*?</details>', page, re.S
    )
    form = re.search(r'<form method="post" action="([^"]+)">(.*?)</form>', menu.group(0), re.S)
    return form.group(1), dict(
        re.findall(r'name="(stage_type|name)" value="([^"]+)"', form.group(2))
    )


def test_rescue_overview_league_creation_and_technical_challenge_picks():
    """Creates leagues and stages through the real forms, a dozen requests on one world."""
    tournament, league = _rescue_tournament()
    client = _client("host", tournament)
    # A sport overview offers only that sport's league type; a sport without leagues has no Teams square.
    assert "Teams" not in _squares(
        client.get(reverse("soccer:landing", kwargs={"slug": tournament.slug}))
    )
    overview = client.get(reverse("rescue:landing", kwargs={"slug": tournament.slug}))
    create = html.unescape(
        re.search(r'href="([^"]*/leagues/new/[^"]*)">Add league<', overview.content.decode()).group(
            1
        )
    )
    assert _league_types(client.get(create).content.decode()) == ["rescue"]
    # A forged soccer pick is refused; the rescue one creates a rescue league.
    client.post(create, {"name": "Forged", "abbrev": "FS", "league_type": "soccer"})
    assert not tournament.leagues.filter(abbrev="FS").exists()
    data = {"name": "Maze", "abbrev": "MZ", "league_type": "rescue", "rescue_subleague": "maze"}
    assert client.post(create, data).status_code == 302
    maze = tournament.leagues.get(abbrev="MZ")
    assert maze.league_type == "rescue"
    assert list(maze.stages.values_list("name", flat=True)) == ["Main competition"]
    # Without a sport every choice stays.
    form = client.get(reverse("tournament:league_create", kwargs={"slug": tournament.slug}))
    assert set(_league_types(form.content.decode())) == {"soccer", "rescue", "onstage"}

    # Picking Technical Challenge creates the stage and opens it.
    action, fields = _stage_pick(client, league)
    assert fields == {"stage_type": "technical_challenge", "name": "Technical Challenge"}
    response = client.post(action, fields)
    stage = league.stages.get()
    assert (stage.name, stage.stage_type, stage.league_app, stage.order) == (
        "Technical Challenge",
        "technical_challenge",
        "rescue",
        1,
    )
    assert response.url == reverse(
        "rescue:stage", kwargs={"slug": tournament.slug, "abbrev": "RLQ", "pk": stage.pk}
    )
    # A renamed one frees its name: the pick goes by stage type, the name only has to be free.
    StageFactory(
        league=league, name="TC Day 1", league_app="rescue", stage_type="technical_challenge"
    )
    action, fields = _stage_pick(client, league)
    assert fields == {"stage_type": "technical_challenge", "name": "Technical Challenge 2"}
    # A double click opens the one stage.
    first = client.post(action, fields)
    second = client.post(action, fields)
    assert league.stages.count() == 3
    assert second.url == first.url
    assert _stage_pick(client, league)[1]["name"] == "Technical Challenge 3"
    # The same name on another stage type is still refused.
    other = client.post(action, {"stage_type": "line", "name": fields["name"]})
    assert other.status_code == 400
    assert league.stages.count() == 3
