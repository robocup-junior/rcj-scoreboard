"""The scoring graph library and the Scoring graph tab of the Ranking page."""

import copy
import json

import pytest
from django.urls import reverse

from core.rule_graph.model import content_hash
from core.tests.factories import LeagueFactory
from documents.graphs import adopt, bundled, choices, library, overall
from documents.models import RankingSettings, ScoringGraph
from documents.tests.factories import (
    DocumentFactory,
    DocumentTypeFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    add_document,
)
from interviews.tests.factories import InterviewFactory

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
    """The Scoring graph list, or ``league``'s editor."""
    if league is None:
        return reverse(f"{sport}:ranking_graph", kwargs={"slug": tournament.slug})
    return reverse(
        f"{sport}:ranking_graph_edit", kwargs={"slug": tournament.slug, "league": league.pk}
    )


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
        None,  # the league was scored with the bundled graph, not with a library row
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
    gone = next(n for n in draft["nodes"] if n["type"] == "competition")
    draft["nodes"].remove(gone)
    draft["links"] = [
        x for x in draft["links"] if gone["id"] not in (x["from"]["node"], x["to"]["node"])
    ]

    response = host_client.post(
        tab_url(tournament, ir_league),
        {"action": "sync_parts", "graph": json.dumps(draft), "base_hash": content_hash(draft)},
    )

    nodes = json.loads(response.context["graph_text"])["nodes"]
    assert any(
        n["type"] == "competition" and n["settings"]["part"] == gone["settings"]["part"]
        for n in nodes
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
    broken["nodes"].append(bundled.node_of("lone", "competition", 0, 0, "Run", part="run#1"))
    bundled.connect(broken, "lone.score", f"{result['id']}.score")
    row.definition = broken
    row.save()

    with pytest.raises(library.UnusableGraph):
        library.copy_to_league(row, ir_league)

    assert not ScoringGraph.objects.filter(tournament=tournament).exists()


def judged_document(league, name, *titles, counts=True):
    """A document whose rubric has one question per title."""
    document = DocumentFactory(league=league, name=name, counts_toward_ranking=counts)
    block = ReviewBlockFactory(document=document)
    for title in titles:
        ReviewQuestionFactory(review_block=block, title=title)
    return document


def assessed_node(node_id, part, label=""):
    return bundled.node_of(node_id, "assessed", 0, 0, label, part=part)


def test_the_pick_list_groups_names_and_flags_what_does_not_count_or_is_taken(ir_league):
    poster = judged_document(ir_league, "Poster", "Look")
    judged_document(ir_league, "Essay", "Text", counts=False)
    InterviewFactory(league=ir_league, name="Talk")
    graph = {"nodes": [assessed_node("a", ""), assessed_node("b", f"document:{poster.pk}")]}

    groups = choices.assessed_choices(ir_league, graph["nodes"][0], graph)

    assert [(str(title), [label for _, label in options]) for title, options in groups] == [
        ("Documents", ["Essay (not counting)", "Poster (in the graph)"]),
        ("Interviews", ["Talk"]),
    ]


def test_a_forged_pick_on_another_node_is_no_pick(ir_league):
    node = assessed_node("a", "")
    forged = {**assessed_node("b", ""), "settings": {"part": ["x"]}}

    groups = choices.assessed_choices(ir_league, node, {"nodes": [node, forged]})

    assert groups == []


def test_a_stored_pick_the_league_lost_still_shows(ir_league):
    node = assessed_node("a", "document:999999", "Old poster")

    options = choices.assessed_choices(ir_league, node, {"nodes": [node]})

    assert options[0] == ("document:999999", "Old poster (removed from the league)")


def test_add_the_missing_parts_lists_what_the_graph_lacks(host_client, tournament, ir_league):
    library.ensure_graph(ir_league)
    judged_document(ir_league, "Poster", "Look")

    page = host_client.get(tab_url(tournament, ir_league))

    assert page.context["missing_parts"] == ["Poster"]


@pytest.mark.parametrize(
    ("typed", "name"),
    [("Poster", "Essay"), ("My poster", "My poster")],
    ids=["its own name follows the pick", "a name the host chose stays"],
)
def test_picking_another_document_takes_its_questions_and_drops_stale_wires(
    host_client, tournament, ir_league, typed, name
):
    """The Poster's second question has a wire; Essay's rubric has one question of its own."""
    poster = judged_document(ir_league, "Poster", "Look", "Feel")
    essay = judged_document(ir_league, "Essay", "Text", counts=False)
    graph = library.ensure_graph(ir_league).definition
    node = next(
        n
        for n in graph["nodes"]
        if n["type"] == "assessed" and n["settings"]["part"] == f"document:{poster.pk}"
    )
    feel = node["settings"]["questions"][1]["key"]
    graph["nodes"].append(bundled.node_of("extra", "sum", 0, 0))
    bundled.connect(graph, f"{node['id']}.q.{feel}", "extra.in")

    reply = host_client.post(
        tab_url(tournament, ir_league),
        {
            "action": "apply",
            "graph": json.dumps(graph),
            "node": node["id"],
            "values": json.dumps({"label": typed, "part": f"document:{essay.pk}"}),
        },
    ).json()

    item = reply["item"]
    assert (
        item["label"],
        [q["label"] for q in item["settings"]["questions"]],
        len(reply["removed_links"]),
        len(reply["notes"]),
    ) == (name, ["Text"], 1, 1)


def test_the_list_has_a_row_for_a_single_league_too(host_client, tournament, ir_league, row):
    page = host_client.get(tab_url(tournament))

    [only] = page.context["rows"]
    assert (only["league"], only["graph"], only["problems"], only["edit_url"]) == (
        ir_league,
        "Bundled graph of its sport, no graph of its own yet",
        0,
        tab_url(tournament, ir_league),
    )


def test_the_graph_column_says_whether_the_league_changed_its_graph(
    host_client, tournament, ir_league, row
):
    graph = library.ensure_graph(ir_league)
    words = []
    for label in (None, "Renamed"):
        if label:
            graph.definition["nodes"][0]["label"] = label
            graph.save()
        words.append(host_client.get(tab_url(tournament)).context["rows"][0]["graph"])

    assert words == [
        f"Library: {row.name} ({row.year}) \u00b7 unchanged",
        f"Library: {row.name} ({row.year}) \u00b7 changed since copied",
    ]


def test_the_check_column_counts_the_problems_of_the_graph(host_client, tournament, ir_league):
    library.ensure_graph(ir_league)
    ok = host_client.get(tab_url(tournament)).context["rows"][0]["problems"]
    judged_document(ir_league, "Poster", "Look")  # no node in the graph for it yet

    broken = host_client.get(tab_url(tournament)).context["rows"][0]["problems"]

    assert (ok, broken) == (0, 1)


def test_the_editor_names_the_league_and_links_back_to_the_list(host_client, tournament, ir_league):
    page = host_client.get(tab_url(tournament, ir_league))

    html = page.content.decode()
    assert f"Scoring graph \u00b7 {ir_league.name}" in html
    assert f'<a href="{tab_url(tournament)}">Scoring graph</a>' in html


@pytest.fixture
def template_graph(ir_league, row):
    """The league's graph started from a library graph whose first document node names the
    "Poster" template; the league has no document from it. Returns ``(template, league row)``."""
    template = DocumentTypeFactory(name="Poster", audience="soccer", counts_toward_ranking=True)
    node = next(n for n in row.definition["nodes"] if n["settings"].get("part") == "document#1")
    node["settings"]["part"] = f"document#{template.uid}"
    row.save()
    library.copy_to_league(row, ir_league)
    return template


def template_errors(page):
    return [p for p in page.context["problems"] if p["code"].startswith("template-")]


def made_document(tournament, league, template):
    from documents.types import copy_to_tournament

    [copy] = copy_to_tournament([template], tournament)
    return add_document(league, copy)


def test_an_unlinked_template_node_is_kept_with_an_error_and_never_blocks_scoring_or_saving(
    host_client, tournament, ir_league, template_graph
):
    page = host_client.get(tab_url(tournament, ir_league))

    [error] = template_errors(page)
    assert error["level"] == "error" and "0 points" in error["message"]
    assert error["nodes"] == ["document_1_item"]
    node = next(n for n in own_graph(ir_league).definition["nodes"] if n["id"] == "document_1_item")
    [first, *_] = choices.assessed_choices(ir_league, node, own_graph(ir_league).definition)
    assert first == (node["settings"]["part"], "Poster (no document of this league yet)")
    assert f"document#{template_graph.uid}" in page.context["graph_text"]
    assert overall.evaluate(ir_league).error == ""  # scored; the node adds nothing
    url = tab_url(tournament, ir_league)
    base = own_graph(ir_league).definition
    assert save(host_client, url, base, base).status_code == 302


def test_the_node_links_to_the_document_made_later_and_a_save_keeps_the_link(
    host_client, tournament, ir_league, template_graph
):
    document = made_document(tournament, ir_league, template_graph)

    page = host_client.get(tab_url(tournament, ir_league))

    assert template_errors(page) == []
    assert f"document:{document.pk}" in page.context["graph_text"]
    assert f"document:{document.pk}" in str(overall.graph_of(ir_league))
    stored = own_graph(ir_league).definition  # nothing was written by the reads
    assert f"document#{template_graph.uid}" in json.dumps(stored)
    saved = json.loads(page.context["graph_text"])
    saved["nodes"][0]["pos"]["x"] += 10
    assert save(host_client, tab_url(tournament, ir_league), saved, stored).status_code == 302
    assert f"document:{document.pk}" in json.dumps(own_graph(ir_league).definition)


def test_deleting_the_unlinked_node_removes_its_error_and_update_from_library_brings_it_back(
    host_client, tournament, ir_league, template_graph
):
    url = tab_url(tournament, ir_league)
    stored = own_graph(ir_league).definition
    chain = {n["id"] for n in stored["nodes"] if n["id"].startswith("document_1")}
    graph = copy.deepcopy(stored)
    adopt._remove(graph, adopt._cascade(graph, chain))
    assert save(host_client, url, graph, stored).status_code == 302

    assert template_errors(host_client.get(url)) == []
    assert f"document#{template_graph.uid}" not in json.dumps(own_graph(ir_league).definition)

    host_client.post(url, {"action": "update_library"})

    page = host_client.get(url)
    assert [e["code"] for e in template_errors(page)] == ["template-none"]
