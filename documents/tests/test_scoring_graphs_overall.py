"""A league's graph against its parts: the added or removed parts and rubric questions are flagged,
and one evaluation gives a team's total and what it lacks."""

import copy
import uuid
from decimal import Decimal
from fractions import Fraction
from zlib import crc32

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import Stage, TodoDismissal
from core.rule_graph.check import Problem
from core.setup.todo import TodoContext
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory, make_rescue_league
from documents import todo
from documents.graphs import bundled, library, overall
from documents.graphs.parts import parts_of
from documents.models import RankingSettings, ReviewQuestion, ScoringGraph
from documents.tests.factories import ReviewQuestionFactory
from documents.tests.scoring_helpers import _scored_document
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_rescue():
    league = make_rescue_league(TournamentFactory())
    StageFactory(league=league, league_app="rescue", stage_type="line", name="Main", order=1)
    return league


def build_graph():
    """A league with one document, adopted: its graph."""
    league = build_rescue()
    team = TeamFactory(league=league)
    _scored_document(league, "Poster", {team: 8})
    return league, overall.graph_of(league)


rescue = module_world(build_rescue)
graph_world = module_world(build_graph)


def codes(graph, league):
    return [(p.code, p.nodes) for p in overall.part_problems(graph, parts_of(league))]


def test_the_graph_flags_a_new_or_removed_stage_and_names_the_node_of_each_part(graph_world):
    rescue, graph = graph_world
    assert codes(graph, rescue) == [], "a graph built from the parts has nothing to flag"

    stage = StageFactory(
        league=rescue, league_app="rescue", stage_type="maze", name="Final", order=2
    )
    parts = parts_of(rescue)
    assert codes(graph, rescue) == [("part-not-counted", [])]  # no node yet
    synced = overall.sync_parts(graph, parts)
    assert codes(synced, rescue) == [("part-not-counted", [f"stage_{stage.pk}"])]
    assert overall.sync_parts(synced, parts) == synced  # nothing more to add
    assert len(synced["nodes"]) == len(graph["nodes"]) + 1  # the input graph is not changed

    Stage.objects.filter(league=rescue).delete()
    assert [c for c, _ in codes(graph, rescue)] == ["part-removed"]
    assert [row[:2] for row in overall.part_status(rescue, graph)] == [
        ("Poster", "counts"),
        ("Run stage 1", "removed from the league"),  # the library graph's own name for the node
    ]


def _scoring_items(league):
    ctx = TodoContext.load(league.tournament, staff=None)
    return [
        item
        for item in todo.items(league, ctx)
        if item.step in ("scoring_error", "part_not_counted")
    ]


def _scoring_todo(league):
    """``[(step, required, key, title, hint)]`` of the league's scoring to-dos."""
    return [
        (item.step, item.required, item.key, item.title, item.hint)
        for item in _scoring_items(league)
    ]


def _two_scores():
    graph = bundled.empty_graph("Two")
    graph["nodes"].append(bundled.node_of("result2", "result", 1, 0))
    return graph


@pytest.mark.parametrize(
    "definition, hint, bare_hint",
    [
        (lambda: bundled.empty_graph("Empty"), "“Score” needs a link into “score”.", None),
        (lambda: {"format": "something else"}, *["The scoring graph cannot be read: "] * 2),
        (_two_scores, *["There are 2 "] * 2),
    ],
    ids=["nothing wired", "unreadable", "check error"],
)
def test_the_todo_tells_an_error_of_the_stored_graph_without_scoring(
    graph_world, monkeypatch, definition, hint, bare_hint
):
    """``bare_hint``: what a league with nothing to score yet is told about the same graph. An
    empty graph is no error there; a broken one is."""
    rescue, _graph = graph_world

    def scored(*args, **kwargs):
        raise AssertionError("the to-do list must not score")

    monkeypatch.setattr(overall, "evaluate", scored)
    monkeypatch.setattr(overall, "run", scored)
    assert _scoring_todo(rescue) == []  # the league's own graph checks out
    stored = RankingSettings.objects.get(league=rescue).scoring_graph
    stored.definition = definition()
    stored.save()
    [(step, required, key, title, said)] = _scoring_todo(rescue)  # no line per part beside it
    assert (step, required, key) == ("scoring_error", True, f"league:{rescue.pk}:scoring_error")
    assert title.startswith(f"The scoring of {rescue.abbrev} has an error")
    assert said.startswith(hint)

    # One key per error: a dismissed error does not hide another one that comes later.
    (item,) = _scoring_items(rescue)
    assert item.covers and all(cover.startswith(f"{key}:") for cover in item.covers)
    for cover in item.covers:
        TodoDismissal.objects.create(tournament=rescue.tournament, key=cover)
    assert _scoring_items(rescue)[0].dismissed
    # A second error beside the dismissed one: the to-do is back, and its hint names the new one.
    broken = _two_scores()
    if hint.startswith("There"):
        broken["nodes"].append(bundled.node_of("result3", "result", 2, 0))
    stored.definition = broken
    stored.save()
    (back,) = _scoring_items(rescue)
    assert not back.dismissed
    assert f"{key}:{crc32(back.hint.encode()):08x}" not in item.covers

    bare = make_rescue_league(rescue.tournament, abbrev="BARE")
    own = library.ensure_graph(bare)
    assert not parts_of(bare) and _scoring_todo(bare) == []
    own.definition = definition()
    own.save()
    found = _scoring_todo(bare)
    assert [said.startswith(bare_hint) for *_, said in found] == ([True] if bare_hint else [])


def test_the_todo_names_each_part_that_does_not_count_and_makes_no_graph(graph_world):
    rescue, _graph = graph_world
    # A league with nothing to score yet is checked too, in the same queries: also one whose
    # graph names a template, which the notes of the Scoring graph tab would look up.
    own = library.ensure_graph(make_rescue_league(rescue.tournament, abbrev="BARE"))
    named = next(n for n in own.definition["nodes"] if n["settings"].get("part") == "document#1")
    named["settings"]["part"] = f"document#{uuid.uuid4()}"
    own.save()
    ctx = TodoContext.load(rescue.tournament, staff=None)
    assert len(ctx.leagues) == 2
    with CaptureQueriesContext(connection) as queries:
        todo._load_scoring(ctx, ctx.data["documents"])
    # The stored graphs, then the documents and the interviews with their rubrics, each for
    # all leagues at once (``core/tests/test_dashboard_timeline.py`` proves it does not grow).
    assert len(queries) == 5, [q["sql"].split(" FROM ")[1][:40] for q in queries]

    StageFactory(league=rescue, league_app="rescue", stage_type="maze", name="Final", order=2)
    key = next(part.key for part in parts_of(rescue) if part.label == "Final")
    assert _scoring_todo(rescue) == [
        (
            "part_not_counted",
            False,
            f"league:{rescue.pk}:part_not_counted:{key}",
            f"{rescue.abbrev}: Final is missing from the graph, so it adds nothing.",
            "Connect it on the Scoring graph tab, or dismiss this when it is left out on purpose.",
        )
    ]
    # A league from before graphs came with the league: reading must not make its graph.
    settings = RankingSettings.objects.get(league=rescue)
    settings.scoring_graph = None
    settings.save()
    graphs = ScoringGraph.objects.count()
    assert _scoring_todo(rescue) == []
    assert ScoringGraph.objects.count() == graphs


def test_an_error_among_the_problems_of_the_parts_is_a_scoring_error(graph_world, monkeypatch):
    rescue, _graph = graph_world
    notes = overall.part_problems
    error = Problem("error", "question-count", "A question is counted twice.")
    monkeypatch.setattr(overall, "part_problems", lambda *args: [*notes(*args), error])

    assert [(step, hint) for step, _, _, _, hint in _scoring_todo(rescue)] == [
        ("scoring_error", error.message)
    ]


def test_a_rubric_question_added_or_taken_out_is_flagged_and_sync_follows(graph_world):
    rescue, graph = graph_world
    form = next(n for n in graph["nodes"] if n["type"] == "assessed")
    forged = copy.deepcopy(graph)
    next(n for n in forged["nodes"] if n["type"] == "assessed")["settings"]["questions"] = [
        "junk",
        {"key": 7},
        {"label": "no key"},
    ]
    parts = parts_of(rescue)
    assert [p.code for p in overall.part_problems(forged, parts)] == ["question-added"]
    resynced = overall.sync_parts(forged, parts)
    assert (
        len(next(n for n in resynced["nodes"] if n["type"] == "assessed")["settings"]["questions"])
        == 1
    ), "a forged question list is ignored, not raised on"
    assert len(form["settings"]["questions"]) == 1

    document = next(p.item for p in parts if p.kind == "document")
    added = ReviewQuestionFactory(
        review_block=document.review_blocks.get(), scale_least=0, scale_most=4, title="Extra"
    )
    problems = overall.part_problems(graph, parts_of(rescue))
    assert [p.code for p in problems] == ["question-added"]
    synced = overall.sync_parts(graph, parts_of(rescue))
    form = next(n for n in synced["nodes"] if n["type"] == "assessed")
    assert [(q["key"], q["top"]) for q in form["settings"]["questions"]][-1] == (str(added.pk), "4")
    assert overall.part_problems(synced, parts_of(rescue)) == []

    ReviewQuestion.objects.filter(review_block__document__league=rescue).delete()
    problems = overall.part_problems(graph, parts_of(rescue))
    assert [p.code for p in problems] == ["question-removed"]
    form = next(
        n for n in overall.sync_parts(graph, parts_of(rescue))["nodes"] if n["type"] == "assessed"
    )
    assert len(form["settings"]["questions"]) == 1, "a taken-out question keeps its port"


def test_soccer_scores_and_flags_a_league_whatever_is_typed_in_and_refuses_bad_graphs(
    league, monkeypatch
):
    from core.rule_graph.check import check, errors
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title
    from soccer.models import AwardScore

    typed = TeamFactory(league=league)
    empty = overall.evaluate(league, bundled.empty_graph("Empty"))
    assert (empty.defined, empty.totals, empty.error) == (False, {typed.pk: None}, "")
    graph = overall.graph_of(league)  # the library graph, then its Score node unwired
    graph["links"] = [k for k in graph["links"] if k["to"]["node"] != "result"]
    unwired = overall.evaluate(league, graph)
    assert (unwired.defined, unwired.totals) == (False, {typed.pk: None})
    assert [r["now"] for r in overall.preview(league, graph)] == [None]
    assert overall.evaluate(league).defined  # the league's own graph is wired

    AwardScore.objects.create(team=typed, criterion="sportsmanship", points=Decimal(5))
    huge = bundled.new_graph("Huge")
    huge["nodes"].append(bundled.node_of("hand", "hand", 0, 0, key="sportsmanship"))
    source = "hand.value"
    for n in range(
        7
    ):  # five squared seven times: 5 ** 128, far over the 40 digits a number may have
        huge["nodes"] += [
            bundled.node_of(f"same{n}", "add", 1, n),
            bundled.node_of(f"square{n}", "multiply", 2, n),
        ]
        bundled.connect(huge, source, f"same{n}.terms")
        bundled.connect(huge, source, f"square{n}.factors")
        bundled.connect(huge, f"same{n}.out", f"square{n}.factors")
        source = f"square{n}.out"
    huge["nodes"].append(bundled.node_of("result", "result", 3, 0))
    bundled.connect(huge, source, "result.score")
    assert errors(check(huge)) == []
    result = overall.evaluate(league, huge)
    assert "too large" in result.error
    assert result.defined is False and result.totals == {typed.pk: None}  # not 0, not a fallback
    assert [
        r["error"] == result.error and r["now"] is None for r in overall.preview(league, huge)
    ] == [True]

    AwardScore.objects.filter(criterion="sportsmanship").delete()
    scored = TeamFactory(league=league)
    _scored_document(league, "Poster", {scored: 8})
    interview = InterviewFactory(league=league)
    score_by_title(
        interview,
        scored,
        interviewer_user(league.tournament),
        {"Design": 3, "Code": 3, "Teamwork": 5},
    )
    AwardScore.objects.create(team=typed, criterion="interview", points=Decimal(3))
    result = overall.evaluate(league)
    # No gameplay place. scored: the documents' mean is 80 / 3 % (two of the three document nodes are
    # unlinked, 0 %) of 13 = 52 / 15; the interview 11 of 22 = 50% of 5 = 2.5. typed: the typed-in 3
    # instead of a computed score.
    assert result.totals == {scored.pk: Decimal(52) / 15 + Decimal("2.5"), typed.pk: Decimal(3)}
    assert result.incomplete == {
        scored.pk: ["no gameplay place"],
        typed.pk: ["no gameplay place", "no scored document"],
    }

    # The check refuses a link into a typed-in score; a stored graph from before is upgraded first,
    # so the league is still scored with its own graph (7 for a team with nothing typed in).
    old = bundled.new_graph("Old")
    old["nodes"] = [
        bundled.node_of("n", "number", 0, 0, value="7"),
        bundled.node_of("h", "hand", 1, 0, key="interview", max="5"),
        bundled.node_of("r", "result", 2, 0),
    ]
    old["links"] = [
        {"id": "a", "type": "number", "from": {"node": "n", "port": "value"},
         "to": {"node": "h", "port": "else"}},
        {"id": "b", "type": "number", "from": {"node": "h", "port": "value"},
         "to": {"node": "r", "port": "score"}},
    ]  # fmt: skip
    stored = RankingSettings.objects.get(league=league).scoring_graph  # made with the league
    stored.definition = old
    stored.save()
    plain = TeamFactory(league=league)
    evaluated = overall.evaluate(league)
    assert [n["type"] for n in evaluated.graph["nodes"]] == ["number", "hand", "result", "if"]
    assert evaluated.totals[plain.pk] == 7

    def broken(*args):
        raise KeyError("provider")

    monkeypatch.setattr(overall, "runs_of", broken)
    with pytest.raises(KeyError):  # only the graph's own evaluation falls back
        overall.evaluate(league)


# --- "All run stages": the main competition's run stages only ----------------------------------


@pytest.fixture
def staged(rescue):
    """A Line league with its Main stage and a Technical Challenge; team A has a run (score 50) in
    Main and the Challenge score 40 (of a best of 40: 100%), team B has neither."""
    from rescue.models import RescueRun
    from rescue.technical_challenge import RescueTechnicalChallengeScore
    from rescue.tests.factories import RescueRunFactory

    challenge = StageFactory(
        league=rescue,
        league_app="rescue",
        stage_type="technical_challenge",
        name="Challenge",
        order=2,
    )
    a, b = TeamFactory(league=rescue, name="A"), TeamFactory(league=rescue, name="B")
    main = rescue.stages.get(name="Main")
    RescueRunFactory(stage=main, team=a, score=50, status=RescueRun.Status.SCORED)
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=a, score=40)
    return main, challenge, a, b


def _all_stages_graph(combine="average"):
    graph = bundled.new_graph("Stages")
    graph["nodes"] += [
        bundled.node_of("all", "allstages", 0, 0, combine=combine),
        bundled.node_of("result", "result", 1, 0),
    ]
    bundled.connect(graph, "all.score", "result.score")
    return graph


def test_all_run_stages_counts_the_main_runs_only_and_flags_the_teams_without_one(rescue, staged):
    main, challenge, a, b = staged
    from rescue.ranking_stages import stage_values

    result = overall.evaluate(rescue, _all_stages_graph())
    assert result.incomplete[b.pk] == ["no runs in Main"]
    assert result.incomplete[a.pk] == []
    # Unwired, the node counts nothing and flags nothing.
    unwired = _all_stages_graph()
    unwired["links"] = []
    assert overall.evaluate(rescue, unwired).incomplete[b.pk] == []

    graph = _all_stages_graph()
    parts = parts_of(rescue)
    status = {label: state for label, state, _node in overall.part_status(rescue, graph, parts)}
    assert status == {"Main": "counts", "Challenge": "missing from the graph"}
    # The card's row for the stage selects the All run stages node.
    nodes = {label: node for label, _state, node in overall.part_status(rescue, graph, parts)}
    assert nodes["Main"] == "all"
    assert [p.code for p in overall.part_problems(graph, parts)] == ["part-not-counted"]
    # "Add the missing parts" adds a node for the Challenge only, not for a covered stage.
    synced = overall.sync_parts(graph, parts)
    assert [n["settings"].get("part") for n in synced["nodes"] if n["type"] == "competition"] == [
        f"stage:{challenge.pk}"
    ]

    # Main alone: A's one run is the best of the league, so 100; the Challenge's 100% is not
    # averaged in (it would still give 100 here, so make it differ below).
    assert stage_values(main)[a.pk] == 100
    assert overall.evaluate(rescue, graph).totals[a.pk] == 100
    # A second run stage halves the average for A (no run there: 0); the Challenge still adds nothing.
    StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Second", order=3)
    assert overall.evaluate(rescue, graph).totals[a.pk] == 50  # (100 + 0) / 2, not / 3


def test_two_stages_with_endless_quotients_normalized_and_weighed_stay_defined():
    """Mean mode and a share of the best give 28-digit quotients; normalized to the best team and
    added they used to pass the 40 digits a number may have, and every total was undefined."""
    from core.rule_graph.check import check, errors
    from core.rule_graph.evaluate import NodeError, evaluate_scores

    third, sixth = Decimal(1) / 3 * 100, Decimal(5) / 7 * 100  # 33.33..., 71.4285714...
    assert overall.stage_value(third) == Fraction(33333333, 1000000)
    graph = bundled.new_graph("Two stages")
    for n, stage in enumerate(("a", "b")):
        graph["nodes"] += [
            bundled.node_of(stage, "competition", 0, n),
            bundled.node_of(f"n{stage}", "normalize", 1, n, mode="best", to="100"),
        ]
        bundled.connect(graph, f"{stage}.score", f"n{stage}.value")
    graph["nodes"] += [
        bundled.node_of(
            "w",
            "weighted",
            2,
            0,
            entries=[
                {"key": "a", "label": "A", "weight": "40"},
                {"key": "b", "label": "B", "weight": "40"},
            ],
        ),
        bundled.node_of("result", "result", 3, 0),
    ]
    bundled.connect(graph, "na.normalized", "w.in.a")
    bundled.connect(graph, "nb.normalized", "w.in.b")
    bundled.connect(graph, "w.total", "result.score")
    assert errors(check(graph)) == []
    four7 = Decimal(4) / 7 * 100  # 57.14285714...
    best = (Decimal("80.12345678901234567890123457"), Decimal("90.98765432109876543210987654"))
    scores = {1: (third, sixth), 2: (four7, third), 3: best}  # per team: stage a, stage b

    def runs_of(read):
        return {
            team: {s: {"score": read(v), "max": None} for s, v in zip("ab", pair, strict=True)}
            for team, pair in scores.items()
        }

    totals = evaluate_scores(graph, runs_of(overall.stage_value))  # no TooLarge
    with pytest.raises(NodeError, match="too large"):  # the 28-digit quotients themselves
        evaluate_scores(graph, runs_of(Fraction))
    # Team 3 is the best in both stages: 0.4 * 100 + 0.4 * 100.
    assert round(float(totals[3]), 4) == 80.0
