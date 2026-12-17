"""The scoring graph library and the Scoring graph tab of the Ranking page."""

import copy
import json

import pytest
from django.urls import reverse

from core.rule_graph.model import content_hash
from core.tests.factories import LeagueFactory, TeamFactory
from documents.graphs import bundled, choices, library, overall
from documents.models import RankingSettings, ScoringGraph
from documents.tests.factories import (
    DocumentFactory,
    DocumentTypeFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    add_document,
    login_host,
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
    ScoringGraph.objects.filter(tournament__isnull=True).delete()
    admin_client.post(reverse("documents:scoring_library"), {"action": "load"})

    assert library.library_rows().count() == len(bundled.LIBRARY)


def test_the_site_library_editor_has_no_problems_card_and_a_blocking_problem_still_refuses_the_save(
    admin_client, tournament, ir_league, row
):
    url = reverse("documents:scoring_library_edit", kwargs={"pk": row.pk})
    page = admin_client.get(url).content.decode()
    assert "rg-problems-card" not in page and "data-rg-problems-template" not in page

    broken = copy.deepcopy(row.definition)
    broken["links"] = [k for k in broken["links"] if k["to"]["node"] != "result"]
    refused = save(admin_client, url, broken, row.definition)

    assert refused.status_code == 400
    html = refused.content.decode()
    assert "Not saved" in html and "Fix these and try again." in html
    assert "rg-problems-card" not in html
    # The reason is in the summary, a link to the node that lacks its input.
    assert 'data-rg-node="result"' in html
    row.refresh_from_db()
    assert any(k["to"]["node"] == "result" for k in row.definition["links"])
    # A tournament's editor keeps the card.
    login_host(admin_client, tournament)
    assert "rg-problems-card" in admin_client.get(tab_url(tournament, ir_league)).content.decode()


def test_deleting_a_library_graph_keeps_the_leagues_copies_and_they_lose_only_the_link(
    admin_client, ir_league, row
):
    mine = own_graph(ir_league)
    assert mine.source == row

    admin_client.post(reverse("documents:scoring_library"), {"action": "delete", "graph": row.pk})

    assert not ScoringGraph.objects.filter(pk=row.pk).exists()
    kept = own_graph(ir_league)
    assert (kept.pk, kept.source, kept.definition) == (mine.pk, None, mine.definition)


def test_loading_the_bundle_updates_a_changed_graph_in_place_and_leaves_the_others(row):
    other = library.library_rows().exclude(pk=row.pk).first()
    stamp, pk = other.updated_at, row.pk
    row.definition = {**row.definition, "name": "Edited by a site admin"}
    row.save()

    written = library.load_bundled()

    assert written >= 1
    row.refresh_from_db()
    assert row.pk == pk
    assert row.definition == next(e for e in bundled.LIBRARY if e["name"] == row.name)["definition"]
    assert library.library_rows().filter(name=row.name).count() == 1
    other.refresh_from_db()
    assert other.updated_at == stamp


def test_a_league_start_replaces_its_graph(ir_league, row):
    first = library.copy_to_league(row, ir_league)

    second = library.copy_to_league(row, ir_league)

    mine = ScoringGraph.objects.filter(tournament=ir_league.tournament)
    assert (list(mine), own_graph(ir_league), second.source) == ([second], second, row)
    assert not ScoringGraph.objects.filter(pk=first.pk).exists()


def test_a_league_has_its_graph_from_the_start_and_a_save_changes_that_row(
    host_client, tournament, ir_league, row
):
    made = own_graph(ir_league)  # made when the league was added, from the library graph
    assert (made.source, made.tournament_id) == (row, tournament.pk)
    url = tab_url(tournament, ir_league)
    page = host_client.get(url)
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
    assert (graph.pk, graph.definition["nodes"][0]["label"]) == (made.pk, "Renamed in the editor")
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


def test_a_league_from_before_graphs_gets_its_graph_the_first_time_it_is_read(
    host_client, tournament, ir_league, row
):
    RankingSettings.objects.filter(league=ir_league).delete()  # a league with no graph row
    ScoringGraph.objects.filter(tournament=tournament).delete()

    response = host_client.get(tab_url(tournament, ir_league))

    assert response.status_code == 200
    assert own_graph(ir_league).source == row  # the library graph of its kind, then its own


def test_an_archived_tournament_shows_a_league_without_a_graph_row_and_writes_nothing(
    host_client, tournament, ir_league, row
):
    RankingSettings.objects.filter(league=ir_league).delete()
    ScoringGraph.objects.filter(tournament=tournament).delete()
    tournament.is_archived = True
    tournament.save()

    response = host_client.get(tab_url(tournament, ir_league))

    assert response.status_code == 200
    assert overall.evaluate(ir_league).defined  # scored with the library graph, unsaved
    assert not RankingSettings.objects.filter(league=ir_league).exists()
    assert not ScoringGraph.objects.filter(tournament=tournament).exists()


def test_a_league_from_before_read_while_the_library_is_empty_keeps_no_graph_and_is_scored_once_it_loads(
    host_client, tournament, ir_league
):
    RankingSettings.objects.filter(league=ir_league).delete()
    ScoringGraph.objects.filter(tournament__isnull=False).delete()  # the copies first
    ScoringGraph.objects.all().delete()
    team = TeamFactory(league=ir_league)

    assert overall.evaluate(ir_league).totals == {team.pk: None}  # nothing to score with yet
    assert host_client.get(tab_url(tournament, ir_league)).status_code == 200
    assert not RankingSettings.objects.filter(league=ir_league).exists()  # a read stored nothing

    library.load_bundled()  # the site admin loads the library
    assert overall.evaluate(ir_league).defined
    assert own_graph(ir_league).source.league_kind == KIND  # and now the league keeps that graph


def test_a_league_of_a_kind_the_library_lacks_gets_the_empty_graph(tournament):
    ScoringGraph.objects.filter(tournament__isnull=True).delete()

    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="NEW")

    graph = own_graph(league)
    assert (
        graph.source,
        [n["type"] for n in graph.definition["nodes"]],
        graph.definition["links"],
    ) == (
        None,
        ["result"],
        [],
    )


def test_a_new_league_gets_the_library_graph_of_its_kind(tournament):
    soccer = LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SV", catalog_key="soccer_vision"
    )
    rescue = LeagueFactory(
        tournament=tournament, league_type="rescue", abbrev="RM", catalog_key="rescue_maze"
    )

    assert (own_graph(soccer).source.league_kind, own_graph(rescue).source.league_kind) == (
        "soccer_vision",
        "rescue_maze",
    )
    assert (
        own_graph(soccer).definition
        == library.library_rows().get(league_kind="soccer_vision").definition
    )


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

    none, *groups = choices.assessed_choices(ir_league, graph["nodes"][0], graph)

    assert none == ("", "None")
    assert [(str(title), [label for _, label in options]) for title, options in groups] == [
        ("Documents", ["Essay (not counting)", "Poster (in the graph)"]),
        ("Interviews", ["Talk"]),
    ]


def test_a_forged_pick_on_another_node_is_no_pick(ir_league):
    node = assessed_node("a", "")
    forged = {**assessed_node("b", ""), "settings": {"part": ["x"]}}

    groups = choices.assessed_choices(ir_league, node, {"nodes": [node, forged]})

    assert groups == [("", "None")]


def test_a_node_still_naming_a_role_shows_none_and_keeps_waiting_for_its_document(ir_league):
    node = assessed_node("a", "document#2", "Document 2")

    options = choices.assessed_choices(ir_league, node, {"nodes": [node]})

    assert options == [("document#2", "None")]  # selected; not a "removed" pick


def test_a_stored_pick_the_league_lost_still_shows(ir_league):
    node = assessed_node("a", "document:999999", "Old poster")

    options = choices.assessed_choices(ir_league, node, {"nodes": [node]})

    assert options[:2] == [
        ("", "None"),
        ("document:999999", "Old poster (removed from the league)"),
    ]


def test_add_the_missing_parts_lists_what_the_graph_lacks(host_client, tournament, ir_league):
    library.ensure_graph(ir_league)
    for name in ("One", "Two", "Three", "Four"):  # the library graph has three document nodes
        judged_document(ir_league, name, "Look")

    page = host_client.get(tab_url(tournament, ir_league))

    assert page.context["missing_parts"] == ["Four"]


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
    graph = overall.graph_of(ir_league)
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
        f"Library: {row.name} ({row.year}) \u00b7 unchanged",
        4,  # the library graph's three document nodes and its interview node: no part yet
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
    # No documents yet: the three document nodes and the interview node are unlinked, an error each.
    before = host_client.get(tab_url(tournament)).context["rows"][0]["problems"]
    judged_document(ir_league, "Poster", "Look")  # the first document node links to it

    after = host_client.get(tab_url(tournament)).context["rows"][0]["problems"]

    assert (before, after) == (4, 3)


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
    assert first == (node["settings"]["part"], "None")  # selected: it links by itself later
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
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in chain]
    graph["links"] = [k for k in graph["links"] if not {k["from"]["node"], k["to"]["node"]} & chain]
    assert save(host_client, url, graph, stored).status_code == 302

    assert template_errors(host_client.get(url)) == []
    assert f"document#{template_graph.uid}" not in json.dumps(own_graph(ir_league).definition)

    host_client.post(url, {"action": "update_library"})

    page = host_client.get(url)
    assert [e["code"] for e in template_errors(page)] == ["template-none"]


def test_update_from_library_gives_the_library_graph_apart_from_the_binding(
    host_client, tournament, ir_league, row
):
    poster = judged_document(ir_league, "Poster", "Look")
    talk = InterviewFactory(league=ir_league, name="Talk")
    url = tab_url(tournament, ir_league)
    host_client.post(url, {"action": "start_from", "graph": str(row.pk)})
    own = own_graph(ir_league).definition
    graph = copy.deepcopy(own)
    gone = {n["id"] for n in graph["nodes"] if n["id"].startswith("document_2")}
    graph["nodes"] = [
        n for n in graph["nodes"] if n["id"] not in gone
    ]  # the league edits its graph
    graph["links"] = [k for k in graph["links"] if not {k["from"]["node"], k["to"]["node"]} & gone]
    assert save(host_client, url, graph, own).status_code == 302

    host_client.post(url, {"action": "update_library"})

    stored, library_graph = own_graph(ir_league).definition, row.definition
    assert {k: v for k, v in stored.items() if k != "nodes"} == {
        k: v for k, v in library_graph.items() if k != "nodes"
    }  # the links, the name, the format: everything but the nodes, equal
    assert len(stored["nodes"]) == len(library_graph["nodes"])
    bound = {}
    for mine, theirs in zip(stored["nodes"], library_graph["nodes"], strict=True):
        assert {k: v for k, v in mine.items() if k != "settings"} == {
            k: v for k, v in theirs.items() if k != "settings"
        }  # id, type, label, position
        if mine["settings"] != theirs["settings"]:
            assert mine["type"] in ("assessed", "competition")
            bound[theirs["settings"]["part"]] = mine["settings"]["part"]
            assert {
                k: v for k, v in mine["settings"].items() if k not in ("part", "questions")
            } == {k: v for k, v in theirs["settings"].items() if k not in ("part", "questions")}
    # The binding is all that differs: the league's one document and its interview; the other
    # roles stay as they are, unlinked.
    assert bound == {"document#1": f"document:{poster.pk}", "interview#1": f"interview:{talk.pk}"}


def test_none_is_offered_saves_and_scores_zero_with_the_error(host_client, tournament, ir_league):
    from documents.tests.scoring_helpers import _scored_document

    team = TeamFactory(league=ir_league)
    poster = _scored_document(ir_league, "Poster", {team: 8})
    url = tab_url(tournament, ir_league)
    own = overall.graph_of(ir_league)
    node = next(n for n in own["nodes"] if n["settings"].get("part") == f"document:{poster.pk}")
    chain = f"{node['id'].removesuffix('_item')}_score"
    assert overall.evaluate(ir_league).outputs[team.pk][chain]["score"] == 8
    assert choices.assessed_choices(ir_league, node, own)[0] == ("", "None")

    graph = copy.deepcopy(own)
    next(n for n in graph["nodes"] if n["id"] == node["id"])["settings"]["part"] = ""
    assert save(host_client, url, graph, own_graph(ir_league).definition).status_code == 302

    assert (
        next(n for n in own_graph(ir_league).definition["nodes"] if n["id"] == node["id"])[
            "settings"
        ]["part"]
        == ""
    )
    page = host_client.get(url)
    [error] = [p for p in page.context["problems"] if p["code"] == "unlinked-none"]
    assert error["level"] == "error" and error["nodes"] == [node["id"]]
    evaluated = overall.evaluate(ir_league)
    assert evaluated.error == "" and evaluated.outputs[team.pk][chain]["score"] == 0
    # Picking the document again links it.
    again = copy.deepcopy(graph)
    next(n for n in again["nodes"] if n["id"] == node["id"])["settings"]["part"] = (
        f"document:{poster.pk}"
    )
    assert save(host_client, url, again, own_graph(ir_league).definition).status_code == 302
    assert overall.evaluate(ir_league).outputs[team.pk][chain]["score"] == 8


def test_a_link_into_a_typed_in_score_is_refused_on_save(host_client, tournament, ir_league):
    library.ensure_graph(ir_league)
    url = tab_url(tournament, ir_league)
    own = own_graph(ir_league).definition
    graph = copy.deepcopy(own)
    hand = next(n for n in graph["nodes"] if n["type"] == "hand")
    graph["nodes"].append(bundled.node_of("n7", "number", 0, 9))
    graph["links"].append(
        {
            "id": "bad",
            "type": "number",
            "from": {"node": "n7", "port": "value"},
            "to": {"node": hand["id"], "port": "else"},
        }
    )

    response = save(host_client, url, graph, own)

    assert response.status_code == 400
    assert own_graph(ir_league).definition == own
    assert "typed-in-input" in [p["code"] for p in response.context["problems"]]
