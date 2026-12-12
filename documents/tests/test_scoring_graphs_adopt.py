"""Starting a league from a library graph: roles are rebound to the league's parts in order, the
chains of roles without a part go, parts the graph lacks get an unwired chain."""

import pytest

from core.rule_graph import check
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, make_rescue_league
from documents.graphs import adopt, bundled, overall
from documents.graphs.parts import parts_of
from documents.tests.scoring_helpers import _scored_document
from interviews.tests.factories import InterviewFactory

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
    assert parts_of_type(graph, "part_score") == [
        f"document:{a.pk}",
        f"document:{b.pk}",
        f"document:{c.pk}",
        f"interview:{interview.pk}",
    ]
    assert f"stage_{stage.pk}" in ids(graph, "part")
    assert f"document_{b.pk}_trim" in ids(graph)
    labels = {n["label"] for n in graph["nodes"]}
    assert {"Main", "Paper", "Paper points", "Paper in %"} <= labels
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
    assert [p for p in parts_of_type(graph, "part_score")] == [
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


def test_a_fourth_document_gets_an_unwired_chain_that_is_flagged_and_reads_its_rubric(rescue):
    *_, fourth = documents(rescue, "A", "B", "C", "D")
    graph = adopted(rescue)
    form = next(
        n
        for n in graph["nodes"]
        if n["type"] == "form" and n["settings"]["part"] == f"document:{fourth.pk}"
    )
    assert [q["top"] for q in form["settings"]["questions"]] == ["10"]
    assert [q["label"] for q in form["settings"]["questions"]] == [
        fourth.review_blocks.get().questions.get().title
    ]
    problems = overall.part_problems(graph, parts_of(rescue))
    assert [p.code for p in problems] == ["part-not-counted"]
    assert "D is not counted" in problems[0].message


def test_a_soccer_league_without_an_interview_keeps_the_typed_in_interview_score(league):
    documents(league, "Poster")
    graph = adopted(league)
    hand = next(n for n in graph["nodes"] if n["id"] == "hand_interview")
    assert not [
        link for link in graph["links"] if link["to"] == {"node": hand["id"], "port": "else"}
    ]
    assert "interview" in entry_keys(graph)
    assert "gameplay" in ids(graph, "part")


def test_a_league_of_a_kind_without_a_library_row_starts_from_its_sports_graph(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer", name="Home made")
    assert bundled.default_definition(league)["name"] == "Soccer ranking"
    assert bundled.default_definition("soccer_vision")["name"] == "Soccer Vision · scoring graph"
