"""The squares of the sport and league overviews (``core.sports`` tools): who sees which, where
each league square lands, and the league actions around them."""

import html
import re

import pytest
from django.test import Client
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from documents.tests.factories import DocumentFactory
from inspection.tests.factories import LeagueInspectionFactory
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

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


@pytest.fixture
def soccer():
    """A soccer tournament: league A set up (inspection, a document), league B bare."""
    tournament = TournamentFactory(is_public=True)
    a = LeagueFactory(tournament=tournament, name="Alpha League", abbrev="AAQ")
    b = LeagueFactory(tournament=tournament, name="Beta League", abbrev="BBQ")
    LeagueInspectionFactory(league=a)
    DocumentFactory(league=a)
    return tournament, a, b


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
    "Documents",
    "Cabinet",
    "People",
}


@pytest.mark.parametrize(
    ("kind", "league_squares", "sport_squares"),
    [
        ("host", LEAGUE_SQUARES, SPORT_SQUARES),
        ("soccer.committee", LEAGUE_SQUARES, SPORT_SQUARES),
        # The public: no Teams page (staff only); the league page keeps its public panels.
        ("anon", set(), {"Schedule"}),
    ],
)
def test_squares_by_caller(soccer, kind, league_squares, sport_squares):
    tournament, a, _b = soccer
    client = _client(kind, tournament)
    assert set(_squares(client.get(_detail(a)))) == league_squares
    assert set(_squares(client.get(_sport(tournament)))) == sport_squares


def test_inspection_and_documents_squares_wait_for_their_setup(soccer):
    tournament, _a, b = soccer
    client = _client("host", tournament)
    assert {"Inspection", "Documents"}.isdisjoint(_squares(client.get(_detail(b))))
    LeagueInspectionFactory(league=b)
    DocumentFactory(league=b)
    assert {"Inspection", "Documents"} <= set(_squares(client.get(_detail(b))))


def test_each_league_square_lands_on_its_page_filtered_to_the_league(soccer):
    tournament, a, b = soccer
    LeagueInspectionFactory(league=b)
    DocumentFactory(league=b)
    teams = {
        lg: [TeamFactory(league=lg, name=f"{lg.abbrev} Team {n}") for n in (1, 2)] for lg in (a, b)
    }
    for lg in (a, b):
        MatchFactory(stage__league=lg, home_team=teams[lg][0], away_team=teams[lg][1], number=lg.pk)
    client = _client("host", tournament)
    squares = _squares(client.get(_detail(a)))

    def page(label):
        response = client.get(squares[label])
        assert response.status_code == 200, label
        return response

    for label in ("Teams", "Cabinet", "Schedule", "Inspection"):
        body = page(label).content.decode()
        assert "AAQ Team 1" in body, label
        assert "BBQ Team 1" not in body, label
    assert [row["league"] for row in page("Documents").context["rows"]] == [a]
    assert page("Ranking").context["selected_leagues"] == [a.pk]
    assert page("Fields & rooms").context["show_picked"] == [f"soccer:{a.pk}"]
    assert page("Standings").context["league"] == a


def test_sport_teams_square_lists_only_the_sports_teams(soccer):
    tournament, a, _b = soccer
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RRQ")
    TeamFactory(league=a, name="Soccer Squad")
    TeamFactory(league=rescue, name="Rescue Squad")
    client = _client("host", tournament)
    body = client.get(_squares(client.get(_sport(tournament)))["Teams"]).content.decode()
    assert "Soccer Squad" in body
    assert "Rescue Squad" not in body


@pytest.mark.parametrize(("kind", "shown"), [("host", True), ("soccer.committee", False)])
def test_delete_sits_on_the_sport_overview_for_league_managers(soccer, kind, shown):
    tournament, a, _b = soccer
    client = _client(kind, tournament)
    delete = reverse("tournament:league_delete", kwargs={"slug": tournament.slug, "abbrev": "AAQ"})
    assert (delete in client.get(_sport(tournament)).content.decode()) is shown
    assert delete not in client.get(_detail(a)).content.decode()


def test_league_edit_cancel_returns_to_the_league_overview(soccer):
    tournament, a, _b = soccer
    client = _client("host", tournament)
    detail = client.get(_detail(a)).content.decode()
    edit = html.unescape(re.search(r'href="([^"]*/edit/[^"]*)">Edit<', detail).group(1))
    form = client.get(edit).content.decode()
    cancel = re.search(r'href="([^"]+)">Cancel<', form).group(1)
    assert html.unescape(cancel) == _detail(a)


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
    select = re.search(r'<select name="league_type".*?</select>', form_html, re.S).group(0)
    return re.findall(r'<option value="([^"]+)"', select)


def test_new_league_from_a_sport_overview_offers_only_that_sport():
    tournament, _league = _rescue_tournament()
    client = _client("host", tournament)
    overview = client.get(reverse("rescue:landing", kwargs={"slug": tournament.slug}))
    create = html.unescape(
        re.search(
            r'href="([^"]*/leagues/new/[^"]*)">\+ New league<', overview.content.decode()
        ).group(1)
    )
    assert _league_types(client.get(create).content.decode()) == ["rescue"]
    # A forged soccer pick is refused; the rescue one creates a rescue league.
    client.post(create, {"name": "Forged", "abbrev": "FS", "league_type": "soccer"})
    assert not tournament.leagues.filter(abbrev="FS").exists()
    data = {"name": "Maze", "abbrev": "MZ", "league_type": "rescue", "rescue_subleague": "maze"}
    assert client.post(create, data).status_code == 302
    league = tournament.leagues.get(abbrev="MZ")
    assert league.league_type == "rescue"
    assert list(league.stages.values_list("name", flat=True)) == ["Main competition"]


def test_new_league_without_a_sport_keeps_every_choice():
    tournament, _league = _rescue_tournament()
    client = _client("host", tournament)
    form = client.get(reverse("tournament:league_create", kwargs={"slug": tournament.slug}))
    assert set(_league_types(form.content.decode())) == {"soccer", "rescue", "onstage"}


def test_picking_technical_challenge_creates_and_opens_it():
    tournament, league = _rescue_tournament()
    client = _client("host", tournament)
    page = client.get(_detail(league)).content.decode()
    menu = re.search(
        r'<details class="row-disclosure" id="rescue-stage-add">.*?</details>', page, re.S
    )
    form = re.search(r'<form method="post" action="([^"]+)">(.*?)</form>', menu.group(0), re.S)
    fields = dict(re.findall(r'name="(stage_type|name)" value="([^"]+)"', form.group(2)))
    assert fields == {"stage_type": "technical_challenge", "name": "Technical Challenge"}
    response = client.post(form.group(1), fields)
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


def test_inspectors_see_the_inspection_square(soccer):
    tournament, a, _b = soccer
    client = _client("soccer.inspector", tournament)
    assert "Inspection" in _squares(client.get(_detail(a)))


def test_a_second_technical_challenge_is_refused_and_no_longer_offered():
    tournament, league = _rescue_tournament()
    client = _client("host", tournament)
    url = reverse("rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": "RLQ"})
    data = {"stage_type": "technical_challenge", "name": "Technical Challenge"}
    client.post(url, data)
    client.post(url, data)  # a double click
    assert league.stages.count() == 1
    assert 'value="technical_challenge"' not in client.get(_detail(league)).content.decode()


def test_a_sport_without_leagues_has_no_teams_square():
    tournament, _league = _rescue_tournament()
    client = _client("host", tournament)
    page = client.get(reverse("soccer:landing", kwargs={"slug": tournament.slug}))
    assert "Teams" not in _squares(page)
