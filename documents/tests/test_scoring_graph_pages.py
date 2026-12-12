"""The scoring graph library and the Scoring graph tab of the Ranking page."""

import copy
import json

import pytest
from django.urls import reverse

from core.rule_graph.model import content_hash
from core.tests.factories import LeagueFactory
from documents.graphs import bundled, library
from documents.models import RankingSettings, ScoringGraph

pytestmark = pytest.mark.django_db

KIND = "soccer_infrared"


@pytest.fixture
def ir_league(tournament):
    """A league of the catalog league the bundled Soccer graph is for."""
    return LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SIR", catalog_key=KIND
    )


@pytest.fixture
def row(ir_league):
    """The library graph of the league's kind."""
    library.load_bundled()
    return library.rows_for(ir_league)[0]


def tab_url(tournament, league=None, sport="soccer"):
    url = reverse(f"{sport}:ranking_graph", kwargs={"slug": tournament.slug})
    return f"{url}?league={league.pk}" if league else url


def own_graph(league):
    return RankingSettings.objects.get(league=league).scoring_graph


def save(client, url, graph, base):
    return client.post(
        url, {"action": "save", "graph": json.dumps(graph), "base_hash": content_hash(base)}
    )


def test_loading_the_bundled_graphs_fills_the_library(admin_client):
    admin_client.post(reverse("documents:scoring_library"), {"action": "load"})

    assert library.library_rows().count() == len(bundled.LIBRARY)


def test_a_league_start_replaces_its_graph(ir_league, row):
    first = library.copy_to_league(row, ir_league)

    second = library.copy_to_league(row, ir_league)

    mine = ScoringGraph.objects.filter(tournament=ir_league.tournament)
    assert (list(mine), own_graph(ir_league), second.source) == ([second], second, row)
    assert not ScoringGraph.objects.filter(pk=first.pk).exists()


def test_a_read_writes_nothing_and_the_first_save_makes_one_graph(
    host_client, tournament, ir_league, row
):
    url = tab_url(tournament, ir_league)
    page = host_client.get(url)
    nothing = (ScoringGraph.objects.count(), RankingSettings.objects.count())
    draft = json.loads(page.context["graph_text"])
    draft["nodes"][0]["label"] = "Renamed in the editor"

    host_client.post(
        url,
        {
            "action": "save",
            "graph": json.dumps(draft),
            "base_hash": page.context["base_hash"],
        },
    )

    graph = own_graph(ir_league)
    assert (nothing, graph.source, graph.definition["nodes"][0]["label"]) == (
        (len(bundled.LIBRARY), 0),
        row,
        "Renamed in the editor",
    )
    assert ScoringGraph.objects.filter(tournament=tournament).count() == 1


def test_update_from_library_pulls_in_the_library_graph(host_client, tournament, ir_league, row):
    library.ensure_graph(ir_league)
    row.definition = {**row.definition, "name": "Changed in the library"}
    row.save()

    host_client.post(tab_url(tournament, ir_league), {"action": "update_library"})

    assert own_graph(ir_league).definition["name"] == "Changed in the library"


def test_saving_the_editor_stores_the_graph(host_client, tournament, ir_league):
    stored = library.ensure_graph(ir_league)
    edited = copy.deepcopy(stored.definition)
    edited["nodes"][0]["label"] = "Renamed in the editor"

    save(host_client, tab_url(tournament, ir_league), edited, stored.definition)

    stored.refresh_from_db()
    assert stored.definition["nodes"][0]["label"] == "Renamed in the editor"


def test_a_graph_with_errors_is_not_stored(host_client, tournament, ir_league):
    stored = library.ensure_graph(ir_league)
    before = stored.definition
    unwired = {**copy.deepcopy(before), "links": []}

    response = save(host_client, tab_url(tournament, ir_league), unwired, before)

    stored.refresh_from_db()
    assert (response.status_code, stored.definition) == (400, before)


def test_add_the_missing_parts_puts_a_removed_part_node_back(host_client, tournament, ir_league):
    stored = library.ensure_graph(ir_league)
    draft = copy.deepcopy(stored.definition)
    gone = next(n for n in draft["nodes"] if n["type"] == "part")
    draft["nodes"].remove(gone)
    draft["links"] = [x for x in draft["links"] if gone["id"] not in (x["from"], x["to"])]

    response = host_client.post(
        tab_url(tournament, ir_league),
        {"action": "sync_parts", "graph": json.dumps(draft), "base_hash": content_hash(draft)},
    )

    nodes = json.loads(response.context["graph_text"])["nodes"]
    assert any(
        n["type"] == "part" and n["settings"]["part"] == gone["settings"]["part"] for n in nodes
    )


def test_another_sports_committee_gets_a_404_for_the_league(client_for, tournament, ir_league):
    response = client_for("rescue.committee").get(tab_url(tournament, ir_league, sport="rescue"))

    assert response.status_code == 404


def test_a_new_library_graph_starts_from_the_bundled_graph_of_its_league(admin_client):
    admin_client.post(
        reverse("documents:scoring_library"),
        {"action": "create", "name": "My graph", "catalog": KIND},
    )

    made = ScoringGraph.objects.get(name="My graph")
    assert (made.tournament, made.league_kind) == (None, KIND)


def test_copy_and_delete_in_the_site_library(admin_client, row):
    admin_client.post(reverse("documents:scoring_library_copy", kwargs={"pk": row.pk}))
    made = ScoringGraph.objects.get(name=f"Copy of {row.name}")

    admin_client.post(reverse("documents:scoring_library"), {"action": "delete", "graph": made.pk})

    assert not ScoringGraph.objects.filter(pk=made.pk).exists()


def test_an_archived_tournament_shows_the_graph_without_writing_one(
    host_client, tournament, ir_league
):
    tournament.is_archived = True
    tournament.save()

    response = host_client.get(tab_url(tournament, ir_league))

    assert (response.status_code, ScoringGraph.objects.filter(tournament=tournament).count()) == (
        200,
        0,
    )


def test_a_library_graph_the_league_cannot_use_is_refused(tournament, ir_league, row):
    """The result hangs on the first run stage, which a Soccer league has not."""
    broken = copy.deepcopy(row.definition)
    result = next(n for n in broken["nodes"] if n["type"] == "result")
    broken["links"] = [x for x in broken["links"] if x["to"]["node"] != result["id"]]
    broken["nodes"].append(bundled.node_of("lone", "part", 0, 0, "Run", part="run#1"))
    bundled.connect(broken, "lone.score", f"{result['id']}.score")
    row.definition = broken
    row.save()

    with pytest.raises(library.UnusableGraph):
        library.copy_to_league(row, ir_league)

    assert not ScoringGraph.objects.filter(tournament=tournament).exists()
