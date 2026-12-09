"""The squares of the sport and league overviews (``core.sports`` tools): who sees which, where
each league square lands, and the league actions around them."""

import html
import re

import pytest
from django.test import Client
from django.urls import reverse

from core.models import UserPreference
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from documents.tests.factories import DocumentFactory
from inspection.tests.factories import LeagueInspectionFactory
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller, pick_rows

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
    "Interviews",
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


def test_an_inspection_setup_without_an_active_point_has_no_square(soccer):
    tournament, _a, _b = soccer
    league = LeagueFactory(tournament=tournament, abbrev="CCQ")
    LeagueInspectionFactory(league=league, mode=None)  # set up, but the hub offers no point
    assert "Inspection" not in _squares(_client("host", tournament).get(_detail(league)))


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


def test_a_square_filter_is_for_that_visit_and_keeps_every_saved_filter(soccer):
    tournament, a, b = soccer
    LeagueInspectionFactory(league=b)
    DocumentFactory(league=b)
    TeamFactory(league=a, name="Alpha Squad")
    TeamFactory(league=b, name="Beta Squad")
    client = _client("host", tournament)
    # The host's own filters: league A on every page a square opens (the link without once=1).
    for url in _squares(client.get(_detail(a))).values():
        client.get(url.replace("&once=1", ""))
    saved = dict(UserPreference.objects.values_list("key", "value"))
    assert saved, "the plain links save their filter"

    b_squares = _squares(client.get(_detail(b)))
    for url in [*b_squares.values(), *_squares(client.get(_sport(tournament))).values()]:
        assert client.get(url).status_code == 200, url
    assert dict(UserPreference.objects.values_list("key", "value")) == saved

    clicked = client.get(b_squares["Teams"]).content.decode()
    assert "Beta Squad" in clicked
    assert "Alpha Squad" not in clicked
    teams = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    restored = client.get(teams).content.decode()
    assert "Alpha Squad" in restored
    assert "Beta Squad" not in restored


def test_the_documents_square_shows_its_league_as_a_chip_with_clear(soccer):
    tournament, a, _b = soccer
    client = _client("host", tournament)
    square = _squares(client.get(_detail(a)))["Documents"]
    body = client.get(square).content.decode()
    chips = re.findall(r'<a class="chip"[^>]*>League <b>([^<]+)</b>', body)
    assert chips == ["AAQ"]
    clear = html.unescape(re.search(r'<a class="clear"[^>]*href="([^"]+)"', body).group(1))
    assert clear.endswith("?clear=1&sport=soccer")
    cleared = client.get(clear)
    assert [row["league"].abbrev for row in cleared.context["rows"]] == ["AAQ", "BBQ"]
    # An action on the one-off visit comes back to it, not to the saved filter.
    doc = a.documents.get()
    data = {"action": "set_requirement", "item": doc.pk, "requirement": doc.requirement}
    assert client.post(square, data).url == square


@pytest.mark.parametrize(("kind", "shown"), [("host", True), ("soccer.committee", False)])
def test_delete_sits_on_the_sport_overview_for_league_managers(soccer, kind, shown):
    tournament, a, _b = soccer
    client = _client(kind, tournament)
    delete = reverse("tournament:league_delete", kwargs={"slug": tournament.slug, "abbrev": "AAQ"})
    assert (delete in client.get(_sport(tournament)).content.decode()) is shown
    assert delete not in client.get(_detail(a)).content.decode()


def _delete_link(page, url_name, **kwargs) -> str:
    path = re.escape(reverse(f"tournament:{url_name}", kwargs=kwargs))
    return html.unescape(re.search(rf'href="({path}[^"]*)">Delete<', page).group(1))


def test_delete_from_an_overview_returns_to_it(soccer):
    tournament, a, _b = soccer
    client = _client("host", tournament)
    team = TeamFactory(league=a)
    teams = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    # Delete sits at the end of the team editor and returns to the Teams page.
    edit = reverse(
        "tournament:team_edit", kwargs={"slug": tournament.slug, "abbrev": "AAQ", "pk": team.pk}
    )
    delete = _delete_link(
        client.get(edit).content.decode(),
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


def test_league_edit_cancel_returns_to_the_league_overview(soccer):
    tournament, a, _b = soccer
    client = _client("host", tournament)
    detail = client.get(_detail(a)).content.decode()
    edit = html.unescape(re.search(r'href="([^"]*/edit/[^"]*)">Edit<', detail).group(1))
    form = client.get(edit).content.decode()
    cancel = re.search(r'href="([^"]+)">Cancel<', form).group(1)
    assert html.unescape(cancel) == _detail(a)


@pytest.mark.parametrize(("abbrev", "lands"), [("AAQ", "next"), ("AZQ", "new league page")])
def test_league_edit_save_returns_to_next_unless_the_code_changed(soccer, abbrev, lands):
    tournament, a, _b = soccer
    client = _client("host", tournament)
    sport = _sport(tournament)
    edit = reverse("tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": "AAQ"})
    data = {"name": "Alpha", "abbrev": abbrev, "league_type": "soccer"}
    scoring = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}
    response = client.post(f"{edit}?next={sport}", {**data, **scoring})
    a.refresh_from_db()
    assert response.url == (sport if lands == "next" else _detail(a))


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


def test_new_league_from_a_sport_overview_offers_only_that_sport():
    tournament, _league = _rescue_tournament()
    client = _client("host", tournament)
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
    league = tournament.leagues.get(abbrev="MZ")
    assert league.league_type == "rescue"
    assert list(league.stages.values_list("name", flat=True)) == ["Main competition"]


def test_new_league_without_a_sport_keeps_every_choice():
    tournament, _league = _rescue_tournament()
    client = _client("host", tournament)
    form = client.get(reverse("tournament:league_create", kwargs={"slug": tournament.slug}))
    assert set(_league_types(form.content.decode())) == {"soccer", "rescue", "onstage"}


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


def test_picking_technical_challenge_creates_and_opens_it():
    tournament, league = _rescue_tournament()
    client = _client("host", tournament)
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


def test_each_further_technical_challenge_gets_the_next_free_name():
    tournament, league = _rescue_tournament()
    client = _client("host", tournament)
    # A renamed one frees its name: the pick goes by stage type, the name only has to be free.
    StageFactory(
        league=league, name="TC Day 1", league_app="rescue", stage_type="technical_challenge"
    )
    for name in ("Technical Challenge", "Technical Challenge 2", "Technical Challenge 3"):
        action, fields = _stage_pick(client, league)
        assert fields == {"stage_type": "technical_challenge", "name": name}
        assert client.post(action, fields).status_code == 302
    assert league.stages.filter(stage_type="technical_challenge").count() == 4


def test_inspectors_see_the_inspection_square_and_it_opens(soccer):
    tournament, a, _b = soccer
    client = _client("soccer.inspector", tournament)
    squares = _squares(client.get(_detail(a)))
    assert set(squares) == {"Inspection"}
    assert client.get(squares["Inspection"]).status_code == 200


def test_a_double_click_on_technical_challenge_opens_the_one_stage():
    tournament, league = _rescue_tournament()
    client = _client("host", tournament)
    url = reverse("rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": "RLQ"})
    data = {"stage_type": "technical_challenge", "name": "Technical Challenge"}
    first = client.post(url, data)
    second = client.post(url, data)  # a double click
    assert league.stages.count() == 1
    assert second.url == first.url
    assert _stage_pick(client, league)[1]["name"] == "Technical Challenge 2"
    # The same name on another stage type is still refused.
    other = client.post(url, {"stage_type": "line", "name": "Technical Challenge"})
    assert other.status_code == 400
    assert league.stages.count() == 1


def test_a_sport_without_leagues_has_no_teams_square():
    tournament, _league = _rescue_tournament()
    client = _client("host", tournament)
    page = client.get(reverse("soccer:landing", kwargs={"slug": tournament.slug}))
    assert "Teams" not in _squares(page)


def test_onstage_has_an_overview_with_its_squares_and_league_actions():
    tournament = TournamentFactory()
    league = LeagueFactory(
        tournament=tournament,
        league_type="onstage",
        abbrev="OSQ",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    TeamFactory(league=league, name="Stage Stars")
    other = LeagueFactory(tournament=tournament, abbrev="SSQ")  # a soccer league
    client = _client("host", tournament)
    landing = reverse("onstage:landing", kwargs={"slug": tournament.slug})
    page = client.get(landing)
    squares = _squares(page)
    assert set(squares) == {"Teams", "Schedule", "Fields & rooms", "People", "Documents", "Cabinet"}
    for label, url in squares.items():
        assert client.get(url).status_code == 200, label
    assert "Stage Stars" in client.get(squares["Teams"]).content.decode()
    body = page.content.decode()
    create = re.search(r'href="([^"]*/leagues/new/[^"]*)">Add league<', body).group(1)
    assert html.unescape(create).endswith("?sport=onstage")
    delete = _delete_link(body, "league_delete", slug=tournament.slug, abbrev="OSQ")
    assert client.get(delete).status_code == 200
    # The sidebar's OnStage group links the overview, like the other sports.
    sidebar = client.get(_detail(league)).content.decode()
    assert f'class="side-group-link" href="{landing}"' in sidebar
    # The league's Schedule square opens the calendar on that league alone.
    schedule = _squares(client.get(_detail(league)))["Schedule"]
    filters = client.get(schedule).context["filters"]
    assert (filters.chip(f"l:{league.pk}"), filters.chip(f"l:{other.pk}")) == ("show", "hide")
    assert client.get(squares["Schedule"]).context["filters"].chip("d:soccer") == "hide"
