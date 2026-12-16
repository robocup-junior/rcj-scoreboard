"""Starting a league from a library graph: roles are rebound to the league's parts in order, the
chains of roles without a part go, parts the graph lacks get an unwired chain."""

import pytest

from core.rule_graph import check
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, make_rescue_league
from documents.graphs import adopt, bundled, overall
from documents.graphs.parts import Part, parts_of
from documents.tests.scoring_helpers import _scored_document
from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

pytestmark = pytest.mark.django_db


@pytest.fixture
def rescue(tournament):
    league = make_rescue_league(tournament)
    StageFactory(league=league, league_app="rescue", stage_type="line", name="Main", order=1)
    return league


def documents(league, *names):
    team = TeamFactory(league=league)
    return [_scored_document(league, name, {team: 5}) for name in names]


def adopted(league):
    graph = adopt.adopt(bundled.default_definition(league), league)
    assert check.errors(check.check(graph)) == []
    return graph


def ids(graph, type=None):
    return [n["id"] for n in graph["nodes"] if type in (None, n["type"])]


def parts_of_type(graph, type):
    return [n["settings"]["part"] for n in graph["nodes"] if n["type"] == type]


def entry_keys(graph):
    weighted = next(n for n in graph["nodes"] if n["type"] == "weighted")
    return [e["key"] for e in weighted["settings"]["entries"]]


def test_roles_are_rebound_to_the_leagues_parts_in_order(rescue):
    a, b, c = documents(rescue, "Poster", "Paper", "Video")
    interview = InterviewFactory(league=rescue)
    graph = adopted(rescue)

    stage = rescue.stages.get()
    assert parts_of_type(graph, "assessed") == [
        f"document:{a.pk}",
        f"document:{b.pk}",
        f"document:{c.pk}",
        f"interview:{interview.pk}",
    ]
    assert f"stage_{stage.pk}" in ids(graph, "competition")
    assert f"document_{b.pk}_trim" in ids(graph)
    labels = {n["label"] for n in graph["nodes"]}
    assert {"Main", "Paper", "Paper in %"} <= labels
    assert not any("Document 1" in label for label in labels)
    # No Technical Challenge in the league: its node and its weights entry are gone. Today's
    # defaults stay: the first run stage 80, the documents 20.
    assert entry_keys(graph) == [f"stage_{stage.pk}", "documents", "interviews"]
    weighted = next(n for n in graph["nodes"] if n["type"] == "weighted")
    assert [e["weight"] for e in weighted["settings"]["entries"]] == ["80", "20", "0"]
    assert overall.part_problems(graph, parts_of(rescue)) == []


def test_a_league_with_two_documents_loses_the_third_chain_and_the_mean_still_works(rescue):
    a, b = documents(rescue, "Poster", "Paper")
    graph = adopted(rescue)
    assert [p for p in parts_of_type(graph, "assessed")] == [
        f"document:{a.pk}",
        f"document:{b.pk}",
    ]
    assert (
        sum(
            1
            for link in graph["links"]
            if link["to"] == {"node": "documents_mean", "port": "terms"}
        )
        == 2
    )
    # No interview either: its chain, mean, rounding and weights entry went with it.
    assert not [i for i in ids(graph) if i.startswith("interviews") or i.startswith("interview_")]
    assert "interviews" not in entry_keys(graph)


def test_a_fourth_document_joins_the_documents_mean_and_reads_its_rubric(rescue):
    *_, fourth = documents(rescue, "A", "B", "C", "D")
    graph = adopted(rescue)
    form = next(
        n
        for n in graph["nodes"]
        if n["type"] == "assessed" and n["settings"]["part"] == f"document:{fourth.pk}"
    )
    question = fourth.review_blocks.get().questions.get()
    assert [(q["label"], q["top"]) for q in form["settings"]["questions"]] == [
        (question.title, "10")
    ]
    assert (
        len([k for k in graph["links"] if k["to"] == {"node": "documents_mean", "port": "terms"}])
        == 4
    )
    assert overall.part_problems(graph, parts_of(rescue)) == []


def test_every_counting_document_and_interview_counts_in_its_mean(rescue):
    team = TeamFactory(league=rescue)
    for name, rating in zip("ABCDE", (10, 8, 6, 4, 2), strict=True):
        _scored_document(rescue, name, {team: rating})
    full, empty = (
        InterviewFactory(league=rescue, name="I1"),
        InterviewFactory(league=rescue, name="I2"),
    )
    user = interviewer_user(rescue.tournament)
    score_by_title(full, team, user, {"Design": 6, "Code": 6, "Teamwork": 10})
    score_by_title(empty, team, user, {"Design": 0, "Code": 0, "Teamwork": 0})

    result = overall.evaluate(rescue)
    out = result.outputs[team.pk]
    # Documents 100, 80, 60, 40, 20 % -> mean 60; the interviews 22 of 22 and 0 of 22 -> mean 50.
    assert (out["documents_mean"]["out"], out["interviews_round"]["out"]) == (60, 50)
    assert result.totals[team.pk] == 12  # the documents weigh 20%: 0.2 * 60
    assert overall.part_problems(result.graph, result.parts) == []


def test_adopt_keeps_the_result_node_even_when_nothing_feeds_it(league):
    graph = bundled.new_graph("Direct")
    part = Part("document#1", "Document 1", "document")
    chain = bundled.chain_for(part, prefix="document_1")
    bundled.add_chain(graph, chain)
    graph["nodes"].append(bundled.node_of("result", "result", 9, 0))
    bundled.connect(graph, "document_1_score.score", "result.score")

    adopted_graph = adopt.adopt(graph, league)  # the league has no document
    assert [n["type"] for n in adopted_graph["nodes"] if n["type"] != "competition"] == ["result"]
    assert [p.code for p in check.check(adopted_graph) if p.level == "error"] == ["needs-input"]


def test_a_soccer_league_without_an_interview_keeps_the_typed_in_interview_score(league):
    documents(league, "Poster")
    graph = adopted(league)
    hand = next(n for n in graph["nodes"] if n["id"] == "hand_interview")
    # The If that chose between the typed-in and the computed interview score goes with the
    # interview chain; the typed-in score then feeds its weights entry itself.
    assert "hand_interview_pick" not in ids(graph)
    assert not [link for link in graph["links"] if link["to"]["node"] == hand["id"]]
    assert {"node": "hand_interview", "port": "value"} in [
        link["from"] for link in graph["links"] if link["to"]["port"] == "in.interview"
    ]
    assert "interview" in entry_keys(graph)
    assert "gameplay" in ids(graph, "competition")


def test_a_league_of_a_kind_without_a_library_row_starts_from_its_sports_graph(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer", name="Home made")
    assert bundled.default_definition(league)["name"] == "Soccer ranking"
    assert bundled.default_definition("soccer_vision")["name"] == "Soccer Vision · scoring graph"


def test_a_new_document_joins_the_mean_even_when_the_optional_maximum_wire_is_gone(rescue):
    documents(rescue, "A", "B")
    graph = adopted(rescue)
    for link in [k for k in graph["links"] if k["to"]["port"] == "maximum"]:
        graph["links"].remove(link)  # the documents are normalized to the best team instead
    for node in graph["nodes"]:
        if node["type"] == "normalize":
            node["settings"]["mode"] = "best"
    documents(rescue, "C")
    synced = overall.sync_parts(graph, parts_of(rescue))
    mean_links = [
        k for k in synced["links"] if k["to"] == {"node": "documents_mean", "port": "terms"}
    ]
    assert len(mean_links) == 3
