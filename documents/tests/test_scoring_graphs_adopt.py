"""A library graph for a league: ``adopt.bind`` gives each role its part in order and changes nothing
else; "Add the missing parts" (``overall.sync_parts``) adds what the league has and the graph lacks."""

import pytest

from core.rule_graph import check
from core.tests.factories import StageFactory, TeamFactory, make_rescue_league
from documents.graphs import adopt, bundled, overall, templates
from documents.graphs.parts import parts_of
from documents.tests.scoring_helpers import _scored_document
from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

pytestmark = pytest.mark.django_db


@pytest.fixture
def rescue(tournament):
    league = make_rescue_league(tournament)
    StageFactory(league=league, league_app="rescue", stage_type="line", name="Main", order=1)
    return league


def bound(league):
    """The library graph of the league's kind, bound to its parts."""
    graph = adopt.bind(bundled.default_definition(league), league)
    assert check.errors(check.check(graph)) == []
    return graph


def parts_of_type(graph, type):
    return [n["settings"]["part"] for n in graph["nodes"] if n["type"] == type]


def mean_terms(graph):
    return [k for k in graph["links"] if k["to"] == {"node": "documents_mean", "port": "terms"}]


def test_roles_are_bound_in_order_and_a_missing_one_stays_unlinked_counting_zero(rescue):
    team = TeamFactory(league=rescue)
    a, b = (_scored_document(rescue, name, {team: 10}) for name in ("Poster", "Paper"))
    graph = bound(rescue)

    assert len(mean_terms(graph)) == 3  # nothing was removed
    assert parts_of_type(graph, "assessed")[2] == "document#3"
    out = overall.evaluate(rescue, graph).outputs[team.pk]
    # Documents 100, 100 and the unlinked node's 0: the mean is 66.67 (Zaupi: kept as it is).
    assert round(float(out["documents_mean"]["out"]), 2) == 66.67

    c = _scored_document(rescue, "Video", {team: 5})
    interview = InterviewFactory(league=rescue)
    library_graph = bundled.default_definition(rescue)

    graph = bound(rescue)

    stage = rescue.stages.get()
    assert parts_of_type(graph, "assessed") == [
        f"document:{a.pk}",
        f"document:{b.pk}",
        f"document:{c.pk}",
        f"interview:{interview.pk}",
    ]
    assert parts_of_type(graph, "competition") == [f"stage:{stage.pk}", "challenge#1"]
    # Ids, names, links and weights are the library graph's own.
    assert [(n["id"], n["label"], n["pos"]) for n in graph["nodes"]] == [
        (n["id"], n["label"], n["pos"]) for n in library_graph["nodes"]
    ]
    assert graph["links"] == library_graph["links"]
    weighted = next(n for n in graph["nodes"] if n["type"] == "weighted")
    assert [e["weight"] for e in weighted["settings"]["entries"]] == ["80", "0", "20", "0"]
    # The league has no Technical Challenge: that node waits, unlinked.
    assert [(p.code, p.nodes) for p in templates.unlinked_problems(graph, rescue)] == [
        ("unlinked-position", ["challenge_1"])
    ]
    assert overall.part_problems(graph, parts_of(rescue)) == []


def test_add_the_missing_parts_adds_each_further_document_and_the_mean_counts_them_all(rescue):
    """Five documents and two interviews on a graph with three document nodes: slow because each
    document builds its rubric and reviews, and the facets share them."""
    team = TeamFactory(league=rescue)
    docs = [
        _scored_document(rescue, name, {team: rating})
        for name, rating in zip("ABCDE", (10, 8, 6, 4, 2), strict=True)
    ]
    full, empty = (
        InterviewFactory(league=rescue, name="I1"),
        InterviewFactory(league=rescue, name="I2"),
    )
    user = interviewer_user(rescue.tournament)
    score_by_title(full, team, user, {"Design": 6, "Code": 6, "Teamwork": 10})
    score_by_title(empty, team, user, {"Design": 0, "Code": 0, "Teamwork": 0})
    graph = bound(rescue)
    taken = [int(p.split(":")[1]) for p in parts_of_type(graph, "assessed") if "document:" in p]
    assert [d.pk in taken for d in docs] == [True, True, True, False, False]

    synced = overall.sync_parts(graph, parts_of(rescue))  # the parts the graph lacks

    for fourth in docs[3:]:
        form = next(
            n
            for n in synced["nodes"]
            if n["type"] == "assessed" and n["settings"]["part"] == f"document:{fourth.pk}"
        )
        question = fourth.review_blocks.get().questions.get()
        assert [(q["label"], q["top"]) for q in form["settings"]["questions"]] == [
            (question.title, "10")
        ], "a document added by Add the missing parts reads its rubric"
    assert len(mean_terms(synced)) == 5  # they join the documents' mean
    assert overall.part_problems(synced, parts_of(rescue)) == []
    result = overall.evaluate(rescue, synced)
    out = result.outputs[team.pk]
    # Documents 100, 80, 60, 40, 20 % -> mean 60; the interviews 22 of 22 and 0 of 22 -> mean 50.
    assert (out["documents_mean"]["out"], out["interviews_round"]["out"]) == (60, 50)
    assert result.totals[team.pk] == 12  # the documents weigh 20%: 0.2 * 60
    assert overall.part_problems(result.graph, result.parts) == []

    for link in [k for k in graph["links"] if k["to"]["port"] == "maximum"]:
        graph["links"].remove(link)  # the documents are normalized to the best team instead
    for node in graph["nodes"]:
        if node["type"] == "normalize":
            node["settings"]["mode"] = "best"
    resynced = overall.sync_parts(graph, parts_of(rescue))
    assert len(mean_terms(resynced)) == 5, "new documents join the mean without the maximum wire"
